"""三角面主轴与剖面测量，使用同包围尺寸的实心、贯穿、盲孔和断壁反例。"""

import json

import numpy as np
import pytest

from toolkits.studio_chat.craft_section_probe import probe_shape
from toolkits.studio_chat.scene_geometry import _Box, _build, _Lathe, _rotation, _Torus


def _lathe(profile: list[list[float]]) -> np.ndarray:
    return _build(_Lathe(id="m", type="lathe", segments=32, profile=profile))[0]


def _box(x: float, y: float, z: float) -> np.ndarray:
    return _build(_Box(id="b", type="box"))[0] * np.array([x, y, z])


def _tilt(faces: np.ndarray) -> tuple[np.ndarray, list[float]]:
    rotation = _rotation([33, -49, 65])
    return (
        faces.astype(np.float32) @ rotation.T + np.array([16, -22, 7], np.float32),
        rotation[:, 1].tolist(),
    )


@pytest.mark.parametrize("kind", ["long", "normal"])
def test_world_axis_uses_actual_area_and_handles_subdivided_one_sided_face(kind: str) -> None:
    source = _box(1, 6, 1) if kind == "long" else _box(6, 0.1, 4)
    # 在单个三角形上多次局部细分。只数顶点的估计会向这块细分面偏移。
    patch = source[:1]
    for _ in range(4):
        a, b, c = patch.transpose(1, 0, 2)
        m = patch.mean(axis=1)
        patch = np.concatenate([np.stack([i, j, m], axis=1) for i, j in ((a, b), (b, c), (c, a))])
    faces, axis = _tilt(np.concatenate((patch, source[1:])))
    report = probe_shape(faces, axis, kind, [], "none")
    assert not report["issues"] and report["axis"]["unique"]
    assert report["axis"]["angle"] < 0.01
    perpendicular = np.cross(axis, [0, 0, 1])
    wrong = probe_shape(faces, perpendicular.tolist(), kind, [], "none")
    assert wrong["issues"] and wrong["axis"]["angle"] > 89
    json.dumps(report, allow_nan=False)


def test_no_arbitrary_axis_for_isotropic_surface() -> None:
    report = probe_shape(_box(1, 1, 1), [1, 2, 3], "long", [], "none")
    assert report["axis"]["measured"] is None and not report["issues"]


def test_sections_follow_direction_and_true_intersections_including_planar_ends() -> None:
    faces, axis = _tilt(_lathe([[0, 0], [0.1, 0], [1, 3], [0, 3]]))
    spec = [[0.0, 0.1], [0.5, 0.55], [1.0, 1.0]]
    report = probe_shape(faces, axis, "free", spec, "none")
    assert not report["issues"] and report["length"] == pytest.approx(3, abs=1e-4)
    assert report["maxWidth"] == pytest.approx(2, abs=0.005)
    np.testing.assert_allclose(
        [p["actual"] for p in report["sections"]], [0.1, 0.55, 1.0], atol=0.002
    )
    wrong = probe_shape(faces, [-v for v in axis], "free", spec, "none")
    assert wrong["issues"] and wrong["sections"][0]["actual"] == pytest.approx(1.0)


def test_narrow_peak_not_at_uniform_samples_is_still_measured() -> None:
    faces = _lathe([[1, 0], [1, 0.43], [2, 0.44], [1, 0.45], [1, 1]])
    report = probe_shape(faces, [0, 1, 0], "free", [[0.2, 0.5]], "none")
    assert report["maxWidth"] == pytest.approx(4, abs=1e-4)
    assert not report["issues"]


@pytest.mark.parametrize(
    ("profile", "through", "bowl"),
    [
        ([[0, 0], [1, 0], [1, 1], [0, 1]], False, False),
        ([[0.4, 0], [1, 0], [1, 1], [0.4, 1], [0.4, 0]], True, False),
        ([[0, 0], [1, 0], [1, 1], [0.8, 1], [0.8, 0.1], [0, 0.1]], False, True),
        ([[0, 0], [0.5, 0.25], [0.8, 0.64], [1, 1]], False, True),
    ],
)
def test_distinguish_cavity_types_in_same_bounds(
    profile: list[list[float]], through: bool, bowl: bool
) -> None:
    faces, axis = _tilt(_lathe(profile))
    original = faces.copy()
    bore = probe_shape(faces, axis, "free", [], "through")
    cavity = probe_shape(faces, axis, "free", [], "bowl")
    assert (not bore["issues"]) is through
    assert (not cavity["issues"]) is bowl
    assert (bore["cavity"]["channelRadius"] > 0) is through
    if bowl:
        assert cavity["cavity"]["depth"] > 0.6
        inverted = probe_shape(faces, [-v for v in axis], "free", [], "bowl")
        assert inverted["issues"]
    json.dumps([bore, cavity], allow_nan=False)
    np.testing.assert_array_equal(faces, original)


def test_open_center_needs_surrounding_walls_and_an_unblocked_path() -> None:
    ring = _build(_Torus(id="ring", type="torus", segments=32))[0]
    axis = [0.0, 1.0, 0.0]
    assert not probe_shape(ring, axis, "normal", [], "through")["issues"]
    arc = ring[ring[:, :, 0].min(axis=1) < 0.28]
    assert probe_shape(arc, axis, "free", [], "through")["issues"]
    blocked = np.concatenate((ring, _box(1.0, 0.01, 0.05)))
    assert probe_shape(blocked, axis, "normal", [], "through")["issues"]
    assert probe_shape(blocked, axis, "normal", [], "bowl")["issues"]


@pytest.mark.parametrize("axis", [[0, 0, 0], [0, 0], [0, float("nan"), 1]])
def test_invalid_axes_rejected(axis: list[float]) -> None:
    with pytest.raises(ValueError):
        probe_shape(_box(1, 2, 3), axis, "normal", [], "none")


def test_no_fabricated_width_for_degenerate_faces_or_invalid_requirements() -> None:
    with pytest.raises(ValueError):
        probe_shape(np.zeros((1, 3, 3)), [1, 0, 0], "free", [], "none")
    with pytest.raises(ValueError):
        probe_shape(_box(1, 2, 3), [1, 0, 0], "free", [[0.2, 1.5]], "none")


def test_tiled_multi_plane_intersections_preserve_all_samples_and_coplanar_extrema() -> None:
    source = _box(1, 3, 2)
    sections = [[i / 63, 1] for i in range(64)]
    # 每批端点、切片、重复共面三角形跨过 2048 和 4096 的分块边界。
    tiled = np.tile(source, (351, 1, 1))
    single = probe_shape(source, [0, 1, 0], "long", sections, "none")
    many = probe_shape(tiled, [0, 1, 0], "long", sections, "none")
    np.testing.assert_allclose(
        [s["width"] for s in many["sections"]], [s["width"] for s in single["sections"]], rtol=1e-9
    )
    assert not many["issues"] and len(many["sections"]) == 64
