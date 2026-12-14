"""合成放样连接、分枝根环和控制网重排，不依赖模型或任何真实场景。"""

from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_continuous import attached_blade
from toolkits.studio_chat.craft_sculpt import _component
from toolkits.studio_chat.craft_seam import stitch_spines
from toolkits.studio_chat.craft_shell import fair_panel
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _build, _Loft
from toolkits.studio_chat.scene_patch import patch_mesh


def _pair() -> Record:
    return {
        "objects": [
            {"id": "a", "mesh": "l", "position": [0, 0, -9]},
            {"id": "b", "mesh": "r", "position": [3, 0, -9]},
        ],
        "meshes": [
            dict(
                id="l",
                type="loft",
                axis=[0, 1, 0],
                segments=12,
                twist=20,
                steps=4,
                roundStart=True,
                roundEnd=True,
                sections=[[x, 0, 0, 0.4, 0.24] for x in range(4)],
            ),
            dict(
                id="r",
                type="loft",
                axis=[0, 1, 0],
                segments=12,
                steps=4,
                roundEnd=True,
                sections=[[x, x * 0.05, 0, 0.38, 0.25] for x in range(4)],
            ),
        ],
    }


def test_joined_lofts_share_all_rim_vertices_and_agree_on_normals() -> None:
    spec = _pair()
    original = deepcopy(spec)
    stitch_spines(spec)
    assert spec["objects"] == original["objects"]
    a, b = (_Loft.model_validate(m) for m in spec["meshes"])
    assert not a.caps and not b.caps and a.roundStart and b.roundEnd
    assert not a.roundEnd and not b.roundStart
    left, x = _build(a)
    right, y = _build(b)
    seam = np.roll(left[-12:, 1], 1, axis=0)
    np.testing.assert_allclose(seam, right[:12, 0] + [3, 0, 0], atol=1e-6)
    assert ((np.roll(x[-12:, 1], 1, axis=0) * y[:12, 0]).sum(axis=1) > 0.98).all()
    # 共享环带按两侧各一次闭合，不再出现夹在中间的两个独立圆盖。
    edges: dict[tuple[tuple[float, ...], tuple[float, ...]], int] = {}
    for face in np.vstack([left, right + [3, 0, 0]]).round(5):
        for p, q in zip(face, np.roll(face, 1, axis=0), strict=True):
            a1, b1 = sorted((tuple(p), tuple(q)))
            edges[a1, b1] = edges.get((a1, b1), 0) + 1
    assert set(edges.values()) == {2}


@pytest.mark.parametrize("case", ["fork", "turn", "open", "shared", "gap", "different"])
def test_preserve_independent_caps_for_unprovable_or_ambiguous_join(case: str) -> None:
    spec = _pair()
    match case:
        case "fork":
            spec["meshes"].append({**spec["meshes"][1], "id": "third"})
            spec["objects"].append({"id": "c", "mesh": "third", "position": [3, 0, -9]})
        case "turn":
            spec["meshes"][1]["sections"][1][:3] = [0, 1, 0]
        case "open":
            spec["meshes"][0]["roundStart"] = False
        case "shared":
            spec["objects"].append({"id": "c", "mesh": "r", "position": [6, 0, -9]})
        case "gap":
            spec["objects"][1]["position"][0] = 3.1
        case "different":
            spec["meshes"][0]["segments"] = 18
    original = deepcopy(spec)
    stitch_spines(spec)
    assert spec == original


def test_crossed_grid_recovers_original_points_and_full_thickness() -> None:
    points = [[[x, y, 0.12 * (x**2 + y**2)] for x in (-1, 0, 1)] for y in (-1, 0, 1)]
    points[0][1], points[2][1] = points[2][1], points[0][1]
    with pytest.raises(ValueError):
        patch_mesh(points, 10, 0.1)
    result = fair_panel(points, 10, 0.1)
    assert sorted(p for row in result for p in row) == sorted(p for row in points for p in row)
    faces, normals = patch_mesh(result, 10, 0.1)
    oriented = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
    assert ((oriented * normals.mean(axis=1)).sum(axis=1) > 0).all()


def test_linear_bezier_raised_exactly_in_world_space_without_more_faces() -> None:
    base = {"camera": {"eye": [0, 0, 0], "target": [0, 0, -1], "fov": 50}}
    piece = {
        "id": "sheet",
        "kind": "patch",
        "material": "ink",
        "grid": [[[80, 55, 0], [120, 58, 4]], [[75, 96, 0], [115, 96, 6]]],
        "thickness": 1,
    }
    mesh = _component(base, piece)["meshes"][0]
    grid = np.asarray(mesh["grid"])
    assert grid.shape == (3, 3, 3)
    np.testing.assert_allclose(grid[1], (grid[0] + grid[2]) / 2)
    np.testing.assert_allclose(grid[:, 1], (grid[:, 0] + grid[:, 2]) / 2)
    faces = patch_mesh(mesh["grid"], mesh["steps"], mesh["thickness"])[0]
    assert len(faces) == 4 * mesh["steps"] ** 2 + 8 * mesh["steps"]


def test_thin_support_limits_root_width_but_preserves_maximum_and_tip() -> None:
    base: Record = {
        "camera": {"eye": [0, 0, 0], "target": [0, 0, -1], "fov": 50},
        "materials": [{"id": "ink", "color": "#336699"}],
        "width": 600,
        "height": 350,
    }
    parent = _component(
        base,
        {
            "id": "rail",
            "kind": "loft",
            "material": "ink",
            "points": [[x, 350, 0, 5, 5] for x in (450, 500, 550, 600)],
        },
    )
    blade: Record = {
        "id": "vane",
        "parent": "rail",
        "kind": "blade",
        "material": "ink",
        "points": [[520, 350, 4], [580, 410, 23], [680, 474, 35]],
        "width": 90,
        "thickness": 7,
    }
    axis: list[float] = []
    piece = attached_blade(blade, base, parent, root_axis=axis)
    assert np.linalg.norm(axis) > 0.5
    assert 0 < piece["points"][1][3] <= 5.1
    assert max(row[3] for row in piece["points"]) == pytest.approx(45)
    np.testing.assert_allclose(piece["points"][-1], [680, 474, 35, 0, 0], atol=1e-5)
