"""局部直角坐标装配的几何与预算边界，不读取用户配置或发起模型调用。"""

from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_solid import solid_assembly
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest


def _lens() -> Lens:
    return Lens.model_validate(
        {
            "title": "实体",
            "concept": "曲线装配",
            "rect": [140, 120, 1060, 610],
            "silhouette": "实体",
            "form": "assembly",
            "motion": "rigid",
            "horizonY": 330,
            "groundY": 610,
            "fov": 48,
            "sky": "#002255",
            "horizon": "#999999",
            "fog": "#999999",
            "extinction": 0.08,
            "ambient": 0.31,
            "bloom": 0.12,
            "sun": {"direction": [0.4, 0.8, 0.6]},
            "ground": "solid",
            "floorColor": "#795533",
            "wave": 0.04,
            "reflection": 0.4,
        }
    )


def _plan(*parts: Record, **options: object) -> Record:
    return {
        "materials": [{"id": "steel", "color": "#6487a9"}],
        "pieces": [{"id": f"s{i}", "material": "steel", **part} for i, part in enumerate(parts)],
        **options,
    }


def test_rigid_assembly_tracks_depth_without_changing_scale_or_inputs() -> None:
    raw = _plan(
        {"kind": "box", "at": [-22, 1, 38], "size": [11, 22, 4]},
        {"kind": "box", "at": [22, 1, -38], "size": [11, 22, 4]},
        {"kind": "lathe", "at": [0, 1, 0], "profile": [[0, -10], [16, -7], [12, 8], [0, 9]]},
        {"kind": "torus", "at": [0, 10, 0], "size": [50, 4, 34]},
        {"kind": "tube", "points": [[2, 3, 10], [1, 8, -3], [4, 9, -8]], "radius": 0.5},
        {"kind": "loft", "points": [[-10, 1, 2, 0, 0], [0, 5, 0, 3, 4], [12, 8, 1, 2, 2]]},
        {"kind": "cylinder", "at": [0, 0, 0], "size": [5, 17, 5]},
        {"kind": "cone", "at": [0, 9, 0], "size": [4, 6, 4]},
        hologram=["steel"],
    )
    original = deepcopy(raw)
    a = solid_assembly(_lens(), raw)
    assert raw == original and a == solid_assembly(_lens(), raw)
    assert a["effects"]["hologram"] == ["steel"]
    scene, geometry = prepare_rest(a)
    left, right = scene.objects[:2]
    assert left.mesh == right.mesh and left.scale == right.scale
    scale = left.scale[0] / 11
    np.testing.assert_allclose(
        np.subtract(right.position, left.position), np.array([44, 0, -76]) * scale, atol=1e-5
    )
    ring = geometry.triangles[geometry.owner == 3].reshape(-1, 3)
    np.testing.assert_allclose(np.ptp(ring, axis=0) / scale, [50, 4, 34], atol=1e-4)
    assert a["meshes"][3]["path"][-1] == [2, 6, -18]
    assert a["meshes"][4]["sections"][1] == [10, 4, -2, 3, 4]


@pytest.mark.parametrize("axis", ["x", "y", "z"])
@pytest.mark.parametrize("yaw", [-70.0, 0.0, 35.0])
def test_beam_endpoints_follow_composed_radial_transform(axis: str, yaw: float) -> None:
    raw = _plan(
        {
            "kind": "beam",
            "points": [[1, 2, 3], [6, 14, 38]],
            "width": 2,
            "orbit": {"center": [1, 2, 3], "axis": axis, "count": 4},
        },
        yaw=yaw,
    )
    scene, _ = prepare_rest(solid_assembly(_lens(), raw))
    assert len(scene.objects) == 4
    start = None
    for i, beam in enumerate(scene.objects):
        direction = _rotation(beam.rotation)[:, 1]
        endpoint = np.array(beam.position) - direction * beam.scale[1] / 2
        if start is None:
            start = endpoint
        np.testing.assert_allclose(endpoint, start, atol=4e-6)
        angle = [0.0, 0.0, 0.0]
        angle["xyz".index(axis)] = 90.0 * i
        expected = _rotation([0, yaw, 0]) @ _rotation(angle) @ np.array([5.0, 12.0, 35.0])
        np.testing.assert_allclose(direction, expected / np.linalg.norm(expected), atol=2e-6)


def test_adaptive_curve_budget_preserves_all_repetitions() -> None:
    piece: Record = {
        "kind": "sphere",
        "at": [20, 0, 0],
        "size": [5, 5, 5],
        "segments": 48,
        "orbit": {"axis": "y", "center": [0, 0, 0], "count": 32},
    }
    scene, geometry = prepare_rest(solid_assembly(_lens(), _plan(piece)))
    assert len(scene.objects) == 32 and len(geometry.triangles) <= 18500
    with pytest.raises(ValueError, match="预算"):
        solid_assembly(_lens(), _plan(*[{**piece, "segments": 8} for _ in range(13)]))
    with pytest.raises(ValueError):
        solid_assembly(_lens(), _plan(*[piece] * 41))


@pytest.mark.parametrize(
    "part",
    [
        {"kind": "box", "at": [0, 0, 0], "size": [1, 0, 1]},
        {"kind": "sphere", "at": [0, 0, 0], "size": [1, 2, 3], "segments": True},
        {"kind": "torus", "at": [0, 0, 0], "size": [12, 7, 18]},
        {"kind": "cylinder", "at": [0, 0, 0], "size": [1, 2, 3], "src": "bad"},
        {"kind": "lathe", "at": [0, 0, 0], "profile": [[-2, 1], [3, 4]]},
        {"kind": "beam", "points": [[1, 2, 3], [1, 2, 3]], "width": 1},
        {"kind": "loft", "points": [[0, 1, 2, 1, 1], [2, 4, 1, -1, 0]]},
        {"kind": "tube", "points": [[0, 1, 2], [2, 4, 1]], "radius": 1, "rotation": [0, 0, 0]},
        {"kind": "cone", "at": [0, 0, 0], "size": [1, float("nan"), 1]},
        {"kind": "box", "at": [0, 0, 0], "size": [1, 2, 3], "material": "missing"},
    ],
)
def test_strict_geometry_inputs(part: Record) -> None:
    with pytest.raises(ValueError):
        solid_assembly(_lens(), _plan(part))


def test_out_of_range_pivot_and_yaw_are_rejected() -> None:
    part: Record = {"kind": "box", "at": [0, 0, 0], "size": [2, 3, 4]}
    with pytest.raises(ValueError):
        solid_assembly(_lens(), _plan(part, yaw=71))
    part["orbit"] = {"axis": "z", "center": [1e100, 0, 0], "count": 3}
    with pytest.raises(ValueError, match="枢轴"):
        solid_assembly(_lens(), _plan(part))
