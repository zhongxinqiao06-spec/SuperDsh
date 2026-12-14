"""旋转剖面纵向加密的形状、拓扑和网格预算验证。"""

from copy import deepcopy
from itertools import pairwise
from math import atan2

import numpy as np
import pytest

from toolkits.studio_chat.craft_lathe import profile_levels
from toolkits.studio_chat.scene_geometry import _build, _Lathe


def _turn(profile: list[list[float]]) -> float:
    angles = [atan2(b[1] - a[1], b[0] - a[0]) for a, b in pairwise(profile)]
    return max(abs(b - a) for a, b in pairwise(angles))


def test_nested_levels_smooth_bends_without_moving_original_knots() -> None:
    source = [[0.0, 0.0], [0.42, 0.11], [0.78, 0.35], [1.0, 0.73], [1.06, 1.2]]
    baseline = deepcopy(source)
    levels = profile_levels(source)
    assert 1 <= len(levels) <= 4 and levels == profile_levels(source)
    previous = source
    for refined in levels:
        assert len(previous) < len(refined) <= 64
        assert refined[0] == source[0] and refined[-1] == source[-1]
        assert [p for p in refined if p in previous] == previous
        assert _turn(refined) < _turn(previous)
        assert all(a[0] < b[0] and a[1] < b[1] for a, b in pairwise(refined))
        previous = refined
    levels[0][0][0] = 8
    assert source == baseline and levels[-1][0][0] == 0


def test_keep_poles_linear_flats_and_sharp_shoulders_without_extra_faces() -> None:
    source = [
        [0.0, -1.0],
        [1.0, -1.0],
        [1.0, 0.0],
        [1.0, 0.5],
        [1.1, 0.9],
        [1.12, 1.3],
        [1.0, 1.8],
        [0.6, 2.2],
        [0.0, 2.3],
    ]
    levels = profile_levels(source)
    assert levels
    for refined in levels:
        assert refined[:4] == source[:4]
        assert all(p[0] > 0 for p in refined[1:-1])
        for a, b in pairwise(source):
            part = refined[refined.index(a) : refined.index(b) + 1]
            for axis in (0, 1):
                direction = 1 if b[axis] >= a[axis] else -1
                assert all((q[axis] - p[axis]) * direction >= 0 for p, q in pairwise(part))
        mesh = _Lathe(id="profile", type="lathe", profile=refined, segments=24)
        faces, normals = _build(mesh)
        assert len(faces) == 24 * (2 * (len(refined) - 1) - 2)
        assert np.isfinite(normals).all()
        area = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
        assert (np.linalg.norm(area, axis=1) > 0).all()


def test_narrow_nonmonotone_open_section_keeps_two_distinct_walls() -> None:
    outer = [[2.0, 0.0], [1.94, 0.4], [1.77, 0.8], [1.5, 1.1], [1.1, 1.3]]
    source = outer + [[r - 0.08, y] for r, y in reversed(outer)]
    levels = profile_levels(source)
    assert levels
    for refined in levels:
        assert [p for p in refined if p in source] == source
        top = refined.index(outer[-1])
        external = np.array(refined[: top + 1])
        internal = np.array(refined[top + 1 :][::-1])
        heights = np.unique(np.r_[external[:, 1], internal[:, 1]])
        assert np.all(
            np.interp(heights, external[:, 1], external[:, 0])
            > np.interp(heights, internal[:, 1], internal[:, 0])
        )


@pytest.mark.parametrize(
    "source",
    [
        [],
        [[0, 0], [1, 1]],
        [[0, 0], [1, 1], [2, 2], [4, 4]],
        [[0, 0], [1, 0], [1, 1], [0, 1]],
        [[0, 0], [1, 1], [-1, 2]],
        [[0, 0], [1, 1], [float("inf"), 2]],
        [[0, 0], [1, 1], [float("nan"), 2]],
        [[0, 0], [1, 1], [1]],
        [[0, 0], [0, 1], [1, 2], [2, 4]],
        [[0, 0], [1, 1], [1, 1], [2, 3]],
        [[0, 0], [2, 2], [1, 1], [2, 3]],
        [[0, 0], [3, 3], [1, 3], [3, 1], [4, 0]],
        [[1.0 + i * i / 4096, i] for i in range(64)],
    ],
)
def test_unsuitable_profile_has_no_levels(source: list[list[float]]) -> None:
    assert profile_levels(source) == []
