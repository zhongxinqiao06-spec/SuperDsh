"""用合成光场验证定向大气、微表面与世界空间波浪，不需要模型和数据库。"""

from dataclasses import replace
from io import BytesIO

import numpy as np
from PIL import Image

from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_effect_volume import sun_scatter
from toolkits.studio_chat.scene_effect_water import _normal
from toolkits.studio_chat.scene_effects import Fog, Water
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.scene_raster import ShadowMap, basis, project


def _stage() -> dict[str, object]:
    return {
        "width": 192,
        "height": 112,
        "ambient": 0,
        "light": {"direction": [0, 1, 1], "intensity": 0},
        "horizon": "#000000",
        "background": "#000000",
        "camera": {"eye": [0, 1.5, 5], "target": [0, 0, 0], "fov": 55},
        "meshes": [{"id": "cuboid", "type": "box"}],
        "materials": [{"id": "dark", "color": "#000000"}],
        "objects": [{"id": "box", "mesh": "cuboid", "material": "dark", "position": [0, -2, 0]}],
    }


def test_air_integral_responds_to_sun_direction_depth_occlusion_and_density() -> None:
    scene, geo = prepare_rest(_stage())
    frame = project(scene, geo)
    ids = np.array([frame.width * (frame.height // 2) + frame.width // 2], np.int32)
    source = frame.axes[:, 2]
    shadows = ShadowMap(
        basis(source), 2, np.full(2, 16, np.float32), np.full((32, 32), 1000, np.float32)
    )

    def light(
        distance: float, *, blocked: bool = False, backward: bool = False, density: float = 0.1
    ) -> float:
        view = replace(frame, depth=np.full_like(frame.depth, 1 / distance))
        image = np.zeros((len(frame.depth), 3), np.float32)
        sun_scatter(
            image,
            view,
            ids,
            Fog(color="#aaffff", density=density),
            -source if backward else source,
            np.array([1, 0, 0], np.float32),
            shadows if blocked else None,
        )
        assert np.isfinite(image).all() and not np.any(image[:, 1:])
        assert np.count_nonzero(image) <= 1
        return float(image[ids[0], 0])

    assert light(5) > light(1) > light(1, backward=True) > 0
    assert light(5, blocked=True) == light(5, density=0) == 0


def test_subpixel_waves_are_stable_and_fade_with_projected_footprint() -> None:
    plane = Water(level=0, wave=1)
    points = np.zeros((128, 3), np.float32)
    points[:, 0] = np.linspace(-10, 10, len(points))
    direction = np.repeat(np.array([[0, 0.6, 0.8]], np.float32), len(points), axis=0)
    footprint = np.full(len(points), 0.01, np.float32)
    near = _normal(plane, points, footprint, 0, direction)
    distant = _normal(plane, points, footprint * 1000, 0, direction)
    np.testing.assert_array_equal(near, _normal(plane, points, footprint, 0, direction))
    np.testing.assert_allclose(np.linalg.norm(near, axis=1), 1, atol=1e-6)
    assert abs(near[:, 0]).mean() > 5 * abs(distant[:, 0]).mean()
    assert not np.array_equal(near, _normal(plane, points, footprint, 0.2, direction))


def test_local_light_moves_over_water_and_has_no_out_of_range_reflection() -> None:
    def image(t: float, x: float, radius: float = 12, wave: float = 0.6) -> np.ndarray:
        effects = {
            "bloom": 0,
            "water": {"level": 0, "wave": wave, "reflectivity": 1, "color": "#000000"},
            "pointLights": [
                {"position": [x, 1, -1], "intensity": 3, "radius": radius, "color": "#ff0000"}
            ],
        }
        with Image.open(
            BytesIO(render_scene({**_stage(), "effects": effects, "time": t}))
        ) as picture:
            return np.asarray(picture)

    a = image(0, -2)
    b = image(0, 2)
    assert a[:, :, 0].max() > 100 and not a[:, :, 1:].any()
    assert a[:, :96].sum() > a[:, 96:].sum() and b[:, :96].sum() < b[:, 96:].sum()
    assert not image(0, -2, radius=0.5).any()
    assert np.count_nonzero(a != image(0.5, -2)) > 100
    np.testing.assert_array_equal(image(0, -2, wave=0), image(1, -2, wave=0))
