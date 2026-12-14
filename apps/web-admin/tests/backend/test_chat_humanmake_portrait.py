"""头皮覆盖、五官连续性与姿态变换回归，使用内置的 CC0 基形。"""

import numpy as np
import pytest

from toolkits.studio_chat.humanmake import _data
from toolkits.studio_chat.humanmake_face import features, refine_face
from toolkits.studio_chat.humanmake_garment import Points
from toolkits.studio_chat.humanmake_portrait import _cap, portrait


def _outer_radius(mesh: Points, rays: Points) -> Points:
    # 从头骨内部向所有头皮采样点发射射线，解出逆半径与三角形重心坐标的乘积。
    matrix = mesh.transpose(0, 2, 1)
    weights = np.linalg.inv(matrix[np.abs(np.linalg.det(matrix)) > 1e-10]) @ rays.T
    dist = weights.sum(axis=1)
    hit = np.where((weights.min(axis=1) >= -1e-8) & (dist > 0), 1.0 / np.maximum(dist, 1e-9), 0)
    return hit.max(axis=0)


@pytest.mark.parametrize("style", ["crop", "bob", "swept"])
def test_scalp_inside_shell_with_crown_closed(style: str) -> None:
    rig = _data()
    points = rig["vertices"][np.unique(rig["lod"])]
    top = (points[:, 1] >= 8.03) | ((points[:, 1] >= 7.58) & (points[:, 2] < 0.7))
    origin = np.array([0.0, 7.52, 0.53])
    shell = _cap(style)
    ratios = _outer_radius(shell - origin, points[top] - origin)
    assert np.min(ratios) > 1.01
    # 发缘是唯一开边界，发旋不存在漏光的微小孔洞。
    edges = shell[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2, 3)
    _, indices = np.unique(edges.reshape(-1, 3), axis=0, return_inverse=True)
    ids, counts = np.unique(np.sort(indices.reshape(-1, 2), axis=1), axis=0, return_counts=True)
    assert np.max(counts) == 2
    assert np.max(np.unique(edges.reshape(-1, 3), axis=0)[ids[counts == 1], 1]) < 8.3


def test_hand_covering_mouth_is_not_smoothed_with_face() -> None:
    lips = np.array([[[-0.18, 6.6, 1.5], [0.18, 6.6, 1.5], [0.0, 6.62, 1.54]]])
    hand = lips + [0.0, 0.0, 0.11]
    pieces = refine_face({"lips": lips, "skin": hand}, np.eye(4))
    assert np.any(np.all(pieces["skin"] == hand, axis=(1, 2)))
    assert not np.any(np.all(pieces["skin"] == lips, axis=(1, 2)))


def test_curved_lips_close_both_sides_of_crease() -> None:
    groups = features()
    mouth = np.concatenate(groups["lips"]).reshape(-1, 3)
    crease = np.unique(groups["pupil"][0].reshape(-1, 3), axis=0)
    assert np.all(np.any((mouth[:, None] == crease[None]).all(axis=2), axis=0))
    assert np.ptp(mouth[:, 2]) > 0.13


@pytest.mark.parametrize("style", ["crop", "bob", "swept"])
def test_all_details_follow_head_within_mesh_budget(style: str) -> None:
    frame = np.array(
        [[0.0, 0.0, 1.0, 1.0], [0.0, 1.0, 0.0, 0.8], [-1.0, 0.0, 0.0, 0.5], [0.0, 0.0, 0.0, 1.0]]
    )
    rest = portrait(style, np.eye(4))
    turned = portrait(style, frame)
    assert sum(len(p) for patches in turned.values() for p in patches) <= 3160
    for name, patches in rest.items():
        points = np.concatenate(turned[name])
        assert np.isfinite(points).all()
        np.testing.assert_allclose(points, np.concatenate(patches) @ frame[:3, :3].T + frame[:3, 3])
