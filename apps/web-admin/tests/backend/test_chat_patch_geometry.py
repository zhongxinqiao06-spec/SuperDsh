"""由可解析合成曲面验证控制点、厚壳封边、圆钝端及投影，不读取任何外部模型数据。"""

from collections import Counter
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.scene import render_scene, scene_report, validate_scene
from toolkits.studio_chat.scene_geometry import prepare
from toolkits.studio_chat.scene_patch import patch_mesh
from toolkits.studio_chat.scene_sweep import sweep


def _grid(m: int = 3, n: int = 3) -> list[list[list[float]]]:
    return [
        [[2 * i / (m - 1) - 1, 2 * j / (n - 1) - 1, 0.5 if i == j == 1 else 0.0] for j in range(n)]
        for i in range(m)
    ]


def _scene(**mesh: object) -> dict[str, object]:
    return {
        "width": 128,
        "height": 96,
        "camera": {"eye": [0, 0, 4], "target": [0, 0, 0]},
        "light": {"direction": [-1, -0.5, 1], "shadows": False},
        "materials": [{"id": "skin", "color": "#4f7689", "roughness": 0.24}],
        "meshes": [{"id": "surface", "type": "patch", "grid": _grid(), **mesh}],
        "objects": [{"id": "sample", "mesh": "surface", "material": "skin", "position": [0, 0, 0]}],
    }


def _closed(triangles: np.ndarray) -> None:
    # 以实际共享坐标检查拓扑，每条有向边须有且仅有一条反向配对边。
    _, ids = np.unique(triangles.reshape(-1, 3), axis=0, return_inverse=True)
    faces = ids.reshape(-1, 3)
    edges = Counter((u, v) for face in faces for u, v in zip(face, np.roll(face, -1), strict=True))
    assert all(u != v and count == edges[v, u] == 1 for (u, v), count in edges.items())


@pytest.mark.parametrize("m,n", [(3, 3), (4, 4), (3, 4), (4, 3)])
def test_patch_interpolates_corners_and_respects_tensor_basis(m: int, n: int) -> None:
    grid = _grid(m, n)
    previous = deepcopy(grid)
    triangles, normals = patch_mesh(grid, 8, 0.0)
    assert grid == previous and len(triangles) == 128
    points = triangles.reshape(-1, 3)
    for i in (0, -1):
        for j in (0, -1):
            assert np.any((points == grid[i][j]).all(axis=1))
    center = np.isclose(points[:, :2], 0, atol=1e-7).all(axis=1)
    assert center.any()
    # 只有第 (1,1) 个控制点抬升，中心高度等于两个 Bernstein 系数的乘积乘控制点高度。
    rise = 0.5 * (m - 1) * (n - 1) / 2 ** (m + n - 2)
    np.testing.assert_allclose(points[center, 2], rise, atol=1e-6)
    np.testing.assert_allclose(np.linalg.norm(normals, axis=2), 1, atol=1e-6)
    assert np.all(normals[:, :, 2] > 0)


def test_thick_patch_closes_four_seams_and_preserves_exact_offset() -> None:
    skin, normals = patch_mesh(_grid(), 8, 0)
    shell, directions = patch_mesh(_grid(), 8, 0.24)
    assert len(shell) == 2 * len(skin) + 8 * 8
    _closed(shell)
    upper = shell[: len(skin)]
    lower = shell[len(skin) : 2 * len(skin), ::-1]
    np.testing.assert_allclose((upper + lower) / 2, skin, atol=1e-6)
    np.testing.assert_allclose(upper - lower, 0.24 * normals, atol=1e-6)
    area = np.cross(shell[:, 1] - shell[:, 0], shell[:, 2] - shell[:, 0])
    assert np.all((area * directions.mean(axis=1)).sum(axis=1) > 0)


def test_control_point_edit_changes_real_geometry_but_camera_changes_only_projection() -> None:
    base = _scene(steps=10, thickness=0.06)
    changed = _grid()
    changed[1][1][2] = 1.2
    edited = _scene(steps=10, thickness=0.06, grid=changed)
    side = {**edited, "camera": {"eye": [3, 0.5, 2], "target": [0, 0, 0]}}
    assert validate_scene(validate_scene(base)) == validate_scene(base)
    first, second, third = map(scene_report, (base, edited, side))
    assert first["triangles"] == 480 and second["visibleObjects"] == ["sample"]
    assert first["geometrySha256"] != second["geometrySha256"] == third["geometrySha256"]
    assert len({render_scene(s) for s in (base, edited, side)}) == 3


@pytest.mark.parametrize(
    "change",
    [
        {"grid": _grid(2, 3)},
        {"grid": _grid(3, 5)},
        {"grid": [*_grid()[:2], _grid(3, 4)[0]]},
        {"grid": [[[0, 0, 0]] * 3] * 3},
        {"steps": 25},
        {"steps": 2},
        {"steps": False},
        {"thickness": -1},
        {"thickness": 8},
        {"thickness": float("nan")},
    ],
)
def test_patch_rejects_bad_boundaries_and_folded_shells(change: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        validate_scene(_scene(**change))


@pytest.mark.parametrize("start,end", [(True, False), (False, True), (True, True)])
def test_rounded_ends_keep_ellipse_and_pole_normals(start: bool, end: bool) -> None:
    scene = _scene()
    scene["meshes"] = [
        {
            "id": "surface",
            "type": "loft",
            "axis": [1, 0, 0],
            "segments": 16,
            "steps": 2,
            "sections": [[0, 0, -1, 0.6, 0.3], [0, 0, 1, 0.6, 0.3]],
            "roundStart": start,
            "roundEnd": end,
        }
    ]
    _, geo = prepare(scene)
    _closed(geo.triangles)
    points = geo.triangles.reshape(-1, 3)
    directions = geo.normals.reshape(-1, 3)
    for sign, rounded in ((-1, start), (1, end)):
        endpoint = sign * (1.3 if rounded else 1)
        assert np.max(sign * points[:, 2]) == pytest.approx(sign * endpoint)
        ring = points[points[:, 2] == sign]
        np.testing.assert_allclose(ring[:, :2].max(axis=0), [0.6, 0.3], atol=1e-6)
        if rounded:
            tips = np.isclose(points[:, 2], endpoint)
            assert tips.sum() == 16
            np.testing.assert_allclose(points[tips, :2], 0, atol=1e-6)
            np.testing.assert_allclose(directions[tips, 2], sign, atol=1e-6)
    assert render_scene(scene) == render_scene(validate_scene(scene))


def test_rounded_tips_use_existing_poles_and_charge_extra_bands_before_allocation() -> None:
    sections = [[0.0, 0.0, -1.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.6, 0.3], [0.0, 0.0, 1.0, 0.0, 0.0]]
    triangles, _ = sweep(
        sections,
        axis=None,
        twist=0.0,
        segments=16,
        steps=2,
        caps=True,
        triangle_limit=224,
        round_start=True,
        round_end=True,
    )
    _closed(triangles)
    assert len(triangles) == 224 and abs(triangles[:, :, 2]).max() == 1
    with pytest.raises(ValueError, match="面数超限"):
        sweep(
            sections,
            axis=None,
            twist=0.0,
            segments=16,
            steps=2,
            caps=True,
            triangle_limit=223,
            round_start=True,
            round_end=True,
        )
