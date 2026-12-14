"""程序材质在静止曲面、变形、远景采样及亮度压缩下的性质。"""

import numpy as np
import pytest

from toolkits.studio_chat.scene import _tone, render_scene
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.scene_motion import deform_geometry
from toolkits.studio_chat.scene_raster import fragment_data, project
from toolkits.studio_chat.surface_types import Surface
from toolkits.studio_chat.surfaces import prepare_surfaces, shade_surfaces


def _vessel(kind: str) -> dict[str, object]:
    return {
        "width": 192,
        "height": 128,
        "camera": {"eye": [0, 3, 6], "target": [0, 3, 0]},
        "meshes": [
            {"id": "m", "type": "lathe", "profile": [[1, 1], [1, 3], [1, 5]], "segments": 40}
        ],
        "materials": [
            {
                "id": "surface",
                "color": "#ff0000",
                "surface": {
                    "kind": kind,
                    **({"span": [0.25, 0.4]} if kind == "band" else {}),
                    "color": "#0000ff",
                    "repeat": [8, 1],
                    "fill": 0.5,
                    "emission": 1,
                },
            }
        ],
        "objects": [{"id": "shape", "mesh": "m", "material": "surface", "position": [0, 0, 0]}],
        "motions": [{"type": "rigid", "objects": ["shape"], "period": 2, "travel": [0.4, 0, 0]}],
        "effects": {"water": {"level": 1.4, "wave": 0.1}, "bloom": 0},
    }


def _sample(kind: str, points: np.ndarray) -> np.ndarray:
    scene, geometry = prepare_rest(_vessel(kind))
    normals = np.zeros_like(points)
    normals[:, 2] = 1
    colors = np.zeros_like(points)
    colors[:, 0] = 1
    return shade_surfaces(
        prepare_surfaces(scene, geometry),
        points,
        normals,
        np.zeros(len(points), np.int32),
        colors,
        np.zeros((len(points), 1), np.float32),
    )[0]


def test_gradient_uses_true_nonunit_height() -> None:
    p = np.array([[0, 1, 1], [0, 3, 1], [0, 5, 1]], np.float32)
    np.testing.assert_allclose(
        _sample("gradient", p),
        np.array([[0, 0, 1], [0.5, 0, 0.5], [1, 0, 0]], np.float32),
        atol=1e-5,
    )


def test_radial_repeats_around_object_axis() -> None:
    angle = np.arange(32, dtype=np.float32) * np.pi / 16 + 0.01
    points = np.stack((np.cos(angle), np.full_like(angle, 3), np.sin(angle)), axis=1)
    blue = _sample("radial", points)[:, 2]
    # 第一个着色采样点位于沟槽斜面，中心色应比沟槽更亮。
    assert np.all((blue[1::4] > 0.6) & (blue[1::4] < 0.8))
    np.testing.assert_allclose(blue, np.tile([0, blue[1], 1, 0], 8), atol=1e-4)


@pytest.mark.parametrize("span", [None, [], [0], [0.2, 0.6, 0.8], [-1, 1], [1, 1], [1, 0], [0, 2]])
def test_band_requires_ordered_normalized_height(span: object) -> None:
    with pytest.raises(ValueError):
        Surface.model_validate({"kind": "band", "color": "#abcdef", "span": span})


def test_band_interval_only_applies_to_band_and_keeps_previous_sources_stable() -> None:
    stripe = {"kind": "stripes", "color": "#ef472b"}
    assert "span" not in Surface.model_validate(stripe).model_dump()
    with pytest.raises(ValueError):
        Surface.model_validate({**stripe, "span": [0, 1]})
    with pytest.raises(ValueError):
        Surface.model_validate({**stripe, "kind": "band"})


def test_band_is_continuous_across_normals_and_filtered_at_the_edges() -> None:
    """测量局部高度为 1 到 5 的旋转体。色带在 2 到 2.6 之间，转到背面不应错位。"""
    scene, geometry = prepare_rest(_vessel("band"))
    angles = np.arange(24, dtype=np.float32) * np.pi / 12
    normals = np.stack((np.cos(angles), np.zeros_like(angles), np.sin(angles)), axis=1)
    heights = [1.2, 1.8, 2, 2.2, 2.6, 2.9, 3.2, 4.2]
    points = np.tile(normals, (len(heights), 1))
    n = points.copy()
    points[:, 1] = np.repeat(heights, len(angles))
    count = len(points)
    colors, glow = shade_surfaces(
        prepare_surfaces(scene, geometry),
        points,
        n,
        np.zeros(count, np.int32),
        np.zeros_like(points),
        np.zeros((count, 1), np.float32),
        footprint=np.full(count, 0.2, np.float32),
        view=n,
    )
    expected = np.repeat([0, 0, 0.5, 1, 0.5, 0, 0, 0], len(angles))
    np.testing.assert_allclose(colors[:, 2], expected, atol=1e-5)
    np.testing.assert_allclose(glow[:, 0], expected, atol=1e-5)


@pytest.mark.parametrize("kind", ["radial", "gradient", "grid", "dots", "band"])
def test_surface_binding_moves_with_geometry(kind: str) -> None:
    spec = _vessel(kind)
    scene, rest = prepare_rest(spec)
    moved = deform_geometry(scene, rest, 1)
    for plane in (None, 1.4):
        frame = project(scene, moved, mirror_y=plane, rest=rest)
        pixels = np.flatnonzero(frame.face >= 0).astype(np.int32)
        world, _, _, bind, _ = fragment_data(frame, pixels)
        assert len(world) > 0
        np.testing.assert_allclose(
            world - bind, np.broadcast_to([0.4, 0, 0], world.shape), atol=1e-4
        )
    assert render_scene(spec) != render_scene(dict(spec, time=1))


def test_tone_map_keeps_ratios_and_color_detail() -> None:
    hdr = np.array([[8, 2, 0.5], [0.5, 0.3, 0.2]], np.float32)
    output = _tone(hdr, preserve_hue=True)
    assert output[0, 0] < 1
    assert output[0, 0] / output[0, 1] == pytest.approx(4)
    np.testing.assert_allclose(output[1], hdr[1])
