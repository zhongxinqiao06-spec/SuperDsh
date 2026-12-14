"""用可解析的交点顺序验证多层材质、镜像和可见性审核，不加载业务配置。"""

from io import BytesIO
from typing import cast

import numpy as np
import pytest
from PIL import Image

from toolkits.studio_chat.scene import render_scene, scene_report, validate_scene
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.scene_raster import ShadowMap
from toolkits.studio_chat.scene_transparency import opacity_table


def _stack() -> dict:
    return {
        "width": 128,
        "height": 128,
        "background": "#000000",
        "horizon": "#000000",
        "ambient": 0,
        "camera": {"eye": [0, 0, 5], "target": [0, 0, 0]},
        "light": {"direction": [0, 0, 1], "intensity": 0},
        "effects": {"bloom": 0},
        "meshes": [
            {
                "id": "sheet",
                "type": "mesh",
                "vertices": [[-4, -4, 0], [4, -4, 0], [4, 4, 0], [-4, 4, 0]],
                "faces": [[0, 1, 2], [2, 3, 0]],
            }
        ],
        "materials": [
            {"id": code, "color": rgb, "emission": 0.6, "opacity": alpha}
            for code, rgb, alpha in (
                ("a", "#ff0000", 0.3),
                ("b", "#00ff00", 0.5),
                ("c", "#0000ff", 1),
            )
        ],
        "objects": [
            {"id": code, "mesh": "sheet", "position": [0, 0, z], "material": code}
            for code, z in (("b", 0), ("a", 1), ("c", -1))
        ],
    }


def _pixels(scene: dict) -> np.ndarray:
    with Image.open(BytesIO(render_scene(scene))) as image:
        return np.asarray(image, dtype=float)


@pytest.mark.parametrize("samples", [1, 4])
def test_weighted_visibility_and_shared_edge_on_overlapping_sheets(samples: int) -> None:
    scene = {**_stack(), "samples": samples}
    linear = (_pixels(scene) / 255) ** 2.2
    # 同一实例的共边不重复叠加，两层后透出蓝色背景。
    np.testing.assert_allclose(
        linear, np.broadcast_to([0.18, 0.21, 0.21], linear.shape), atol=0.003
    )
    report = scene_report(scene)
    assert report["backgroundFraction"] == 0
    rows = cast(list[dict], report["objects"])
    assert {r["id"]: r["coverage"] for r in rows} == pytest.approx({"a": 0.3, "b": 0.35, "c": 0.35})
    original = render_scene(scene)
    scene["objects"].reverse()
    assert render_scene(scene) == original


def test_pixel_order_reverses_on_crossing_planes_and_respects_opaque_foreground() -> None:
    scene = _stack()
    scene["objects"][1].update(rotation=[0, 30, 0], position=[0, 0, 0])
    scene["objects"][2]["position"][2] = -2
    image = _pixels(scene)
    assert image[64, 32, 0] > image[64, 96, 0] and image[64, 32, 1] < image[64, 96, 1]
    scene["objects"][2]["position"][2] = 2
    assert scene_report(scene)["visibleObjects"] == ["c"]
    assert _pixels(scene)[:, :, :2].max() == 0


def test_two_interfaces_of_a_closed_shell_and_motion() -> None:
    scene = _stack()
    scene["meshes"].append({"type": "box", "id": "cell"})
    scene["objects"].pop(0)
    scene["objects"][0].update(mesh="cell", scale=[2, 2, 0.5])
    before = _pixels(scene)
    assert (before[64, 64, 0] / 255) ** 2.2 == pytest.approx(0.6 * (1 - 0.7**2), abs=0.004)
    scene["motions"] = [
        {
            "type": "rigid",
            "objects": ["a"],
            "axis": [0, 1, 0],
            "pivot": [0, 0, 0],
            "angle": 10,
            "period": 4,
            "travel": [1, 0, 0],
        }
    ]
    assert not np.array_equal(before, _pixels({**scene, "time": 1.0}))


def test_reflection_keeps_visible_layers_and_opaque_light_occlusion() -> None:
    scene = _stack()
    scene["camera"] = {"eye": [0, 1, 5], "target": [0, 0, 0]}
    scene["effects"]["water"] = {"level": 0, "wave": 0, "reflectivity": 1}
    view = _pixels(scene)
    scene["materials"][0]["opacity"] = 1
    opaque = _pixels(scene)
    assert np.max(abs(view[-32:] - opaque[-32:])) > 10
    scene = _stack()
    scene["objects"] = [scene["objects"][1]]
    world, geo = prepare_rest(scene)
    shadow = ShadowMap.create(geo, np.array([0, 0, 1], np.float32), 128, opacity_table(world))
    trans = shadow.visibility(np.array([[0, 0, 0]], np.float32), np.array([[0, 0, 1]], np.float32))
    assert trans[0] == pytest.approx(0.7)


@pytest.mark.parametrize("distance,transmission", [(2, 1), (0.5, 0.7), (-0.5, 0.35), (-1.5, 0)])
def test_glow_depth_at_each_translucent_interface(distance: float, transmission: float) -> None:
    scene = _stack()
    for m in scene["materials"]:
        m["emission"] = 0
    scene["effects"]["particles"] = [
        {
            "center": [0, 0, distance],
            "size": [0.0001, 0.0001, 0.0001],
            "count": 1,
            "color": "#ffffff",
            "radius": 0.45,
            "intensity": 0.35,
        }
    ]
    filtered = _pixels(scene)
    scene["objects"] = [scene["objects"][2]]
    scene["objects"][0]["position"][2] = -2
    plain = _pixels(scene)
    ratio = np.sum((filtered / 255) ** 2.2) / np.sum((plain / 255) ** 2.2)
    assert ratio == pytest.approx(transmission, abs=0.01)


def test_glass_without_effects_composites_before_tone_mapping() -> None:
    scene = _stack()
    del scene["effects"]
    for m in scene["materials"]:
        m["emission"] = 1
    np.testing.assert_allclose((_pixels(scene)[64, 64] / 255) ** 2.2, [0.3, 0.35, 0.35], atol=0.004)


@pytest.mark.parametrize("value", [0, 0.049, 1.1, False, "0.4", float("nan")])
def test_rejects_non_physical_or_untyped_opacity(value: object) -> None:
    scene = _stack()
    scene["materials"][0]["opacity"] = value
    with pytest.raises(ValueError):
        validate_scene(scene)
