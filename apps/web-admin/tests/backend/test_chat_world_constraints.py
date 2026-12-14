"""局部装配验收要在重新编译后的真实三角面上复核，不能只看修正后的参数。"""

from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import joint_gaps
from toolkits.studio_chat.workspace import encode
from toolkits.studio_chat.world_asset import compile_asset
from toolkits.studio_chat.world_constraints import solve_asset

_PARAMS: Record = {
    "prefix": "kit",
    "size": [8, 10, 4],
    "origin": [7, -4, 2],
    "objects": 20,
    "materials": 2,
    "meshes": 12,
    "triangles": 11000,
}


def _design(*parts: Record) -> Record:
    return {
        "materials": [{"id": "m", "color": "#556677"}],
        "parts": [{"mat": "m", **p} for p in parts],
    }


def _pair(x: float = 3) -> Record:
    return _design(
        {"id": "anchor", "kind": "box", "size": [2, 2, 2]},
        {"id": "leaf", "kind": "box", "center": [x, 0, 0], "size": [1, 1, 1]},
    )


def _gaps(asset: Record, *pairs: tuple[str, str]) -> list[float]:
    scene = {
        **compile_asset(asset, **_PARAMS),
        "width": 64,
        "height": 64,
        "camera": {"eye": [0, 0, 1], "target": [0, 0, 0]},
    }
    return joint_gaps(scene, [("kit." + a, "kit." + b) for a, b in pairs])


def test_overlapping_bounds_are_not_contact_and_follow_is_transitive() -> None:
    data = _design(
        {"id": "root", "kind": "sphere", "size": [2, 2, 2]},
        {"id": "side", "kind": "sphere", "size": [2, 2, 2], "center": [1.6, 1.6, 0]},
        {"id": "cap", "kind": "box", "size": [0.1, 0.2, 0.2], "center": [1.7, 1.6, 0.2]},
        {"id": "pin", "kind": "sphere", "size": [0.1, 0.1, 0.1], "center": [1.8, 1.6, 0.2]},
    )
    links: list[Record] = [
        {"parent": "cap", "child": "pin", "kind": "follow"},
        {"parent": "side", "child": "cap", "kind": "follow"},
        {"parent": "root", "child": "side"},
    ]
    frozen = deepcopy(data)
    solved, proof = solve_asset(data, _PARAMS, links)
    assert data == frozen and solved["parts"][0] == frozen["parts"][0]
    before = proof["proportions"]["before"]["parts"]
    assert all(x >= y for x, y in zip(before["root"]["high"], before["side"]["low"], strict=True))
    assert proof["before"][0]["gap"] > 0.4 and proof["passed"]
    assert _gaps(solved, ("side", "root"))[0] < proof["tolerance"]
    moves = [
        np.subtract(a["center"], b["center"])
        for a, b in zip(solved["parts"][1:], frozen["parts"][1:], strict=True)
    ]
    np.testing.assert_allclose(moves, [moves[0]] * 3)
    assert encode((solved, proof)) == encode(solve_asset(data, _PARAMS, list(reversed(links))))


@pytest.mark.parametrize("kind", ["tube", "loft"])
def test_bridge_anchors_both_ends_on_displaced_lathe_and_other_socket(kind: str) -> None:
    path: list[list[float]] = [[0, 0, 0], [0.8, 0, 0.15], [2, 0, 0]]
    stem: Record = {"id": "stem", "kind": kind, "center": [0.3, -1, 0], "rotation": [0, 0, 90]}
    if kind == "tube":
        stem.update(path=path, radius=0.04)
    else:
        stem.update(axis="y", sections=[[*pt, 0.09, 0.06] for pt in path])
    data = _design(
        {"id": "base", "kind": "cylinder", "center": [0, -3, 0], "size": [2, 1, 2]},
        {
            "id": "crown",
            "kind": "lathe",
            "center": [0, 0.5, 0],
            "profile": [[0, 2], [1, 2], [1.6, 4], [0, 4]],
        },
        stem,
    )
    pairs = [("stem", "base"), ("stem", "crown")]
    assert min(_gaps(data, *pairs)) > 1
    solved, report = solve_asset(
        data, _PARAMS, [{"child": "stem", "parent": "base", "kind": "bridge", "to": "crown"}]
    )
    assert min(report["before"][0]["gaps"]) > 1
    assert max(_gaps(solved, *pairs)) < report["tolerance"]
    proportions = report["proportions"]["after"]
    np.testing.assert_allclose(proportions["center"], _PARAMS["origin"], atol=1e-5)
    np.testing.assert_allclose(proportions["size"], _PARAMS["size"], atol=1e-5)
    assert proportions["parts"]["crown"]["relativeSize"][1] == pytest.approx(0.25)
    points = solved["parts"][2]["path" if kind == "tube" else "sections"]
    np.testing.assert_allclose([points[0][0], points[-1][0]], [-1.5, 3.5], atol=1e-5)
    assert points[1][2] == pytest.approx(0.15, abs=1e-5)


def test_mirrored_loft_must_attach_on_both_sides() -> None:
    data = _design(
        {"id": "core", "kind": "box", "size": [2, 2, 2]},
        {
            "id": "arm",
            "kind": "loft",
            "axis": "z",
            "mirror": "x",
            "sections": [[1.3, 0, 0, 0.2, 0.3], [2, 0.4, 0, 0.22, 0.2], [3, 0.8, 0, 0, 0]],
        },
    )
    solved, proof = solve_asset(data, _PARAMS, [{"parent": "core", "child": "arm"}])
    assert len(proof["after"][0]["gaps"]) == 2
    assert max(_gaps(solved, ("arm", "core"), ("arm.mirror", "core"))) < proof["tolerance"]
    assert solved["parts"][1]["sections"] == data["parts"][1]["sections"]


@pytest.mark.parametrize("center,goal", [(1.0, 1.25), (3.0, 1.25), (3.0, 7.0)])
def test_surface_clearance_accounts_for_changing_normalization(center: float, goal: float) -> None:
    links: list[Record] = [{"child": "leaf", "parent": "anchor", "kind": "gap", "gap": goal}]
    solved, proof = solve_asset(_pair(center), _PARAMS, links)
    assert _gaps(solved, ("leaf", "anchor"))[0] == pytest.approx(goal, abs=proof["tolerance"])
    assert proof["moves"] and proof["after"][0]["passed"]
    assert solve_asset(solved, _PARAMS, links)[1]["moves"] == []


@pytest.mark.parametrize(
    "links,match",
    [
        ([{"child": "leaf", "parent": "other.root"}], "原始 id"),
        ([{"child": "leaf", "parent": "anchor"}] * 2, "冲突"),
        ([{"child": "leaf", "parent": "anchor"}, {"child": "anchor", "parent": "leaf"}], "循环"),
        ([{"child": "leaf", "parent": "anchor", "kind": "gap", "gap": 50}], "不可达"),
        ([{"child": "leaf", "parent": "anchor", "kind": "gap", "gap": 1e-8}], "过小"),
        ([{"child": "leaf", "parent": "anchor", "kind": "gap", "gap": -1}], "gap"),
        ([{"child": "leaf", "parent": "anchor", "kind": "bridge", "to": "leaf"}], "桥接"),
        ([{"child": "leaf", "parent": "anchor", "kind": "bridge", "to": "anchor"}], "支点"),
        (
            [{"child": "leaf", "parent": "anchor", "kind": "touch", "rotation": [1, 0, 0]}],
            "rotation",
        ),
        ([{}] * 25, "24"),
    ],
)
def test_conflicting_and_unreachable_relations_fail_without_changes(
    links: list[Record], match: str
) -> None:
    data = _pair()
    with pytest.raises(ValueError, match=match):
        solve_asset(data, _PARAMS, links)
    assert data == _pair()


def test_repeated_copies_cannot_claim_success_from_first_copy_only() -> None:
    data = _pair()
    data["parts"][1].update(count=2, step=[6, 0, 0])
    with pytest.raises(ValueError, match="不可达"):
        solve_asset(data, _PARAMS, [{"child": "leaf", "parent": "anchor"}])
    with pytest.raises(ValueError, match="不匹配"):
        solve_asset(data, _PARAMS, [{"child": "anchor", "parent": "leaf"}])


def test_repeated_bridge_requires_both_endpoints_even_when_surfaces_cross() -> None:
    repetition: Record = {"count": 2, "step": [3, 0, 0]}
    data = _design(
        {"id": "lower", "kind": "box", "size": [1, 1, 1], "center": [0, -2, 0], **repetition},
        {"id": "upper", "kind": "box", "size": [1, 1, 1], "center": [0, 2, 0], **repetition},
        {
            "id": "tie",
            "kind": "tube",
            "radius": 0.05,
            "path": [[0, -1.75, 0], [0, 0, 0.1], [0, 1.75, 0]],
            **repetition,
        },
    )
    links: list[Record] = [{"child": "tie", "parent": "lower", "to": "upper", "kind": "bridge"}]
    solved, proof = solve_asset(data, _PARAMS, links)
    assert min(proof["before"][0]["gaps"]) > 0.1
    assert max(proof["before"][0]["surfaceGaps"]) < proof["tolerance"]
    assert len(proof["after"][0]["gaps"]) == 4
    assert max(proof["after"][0]["gaps"]) < proof["tolerance"]
    assert (
        max(
            _gaps(
                solved,
                ("tie", "lower"),
                ("tie", "upper"),
                ("tie.1", "lower.1"),
                ("tie.1", "upper.1"),
            )
        )
        < proof["tolerance"]
    )
    data["parts"][1]["step"] = [5, 0, 0]
    with pytest.raises(ValueError, match="不可达"):
        solve_asset(data, _PARAMS, links)


def test_mirror_cannot_follow_single_parent_across_axis() -> None:
    data = _pair()
    data["parts"].append(
        {
            "id": "cap",
            "kind": "box",
            "mat": "m",
            "size": [0.3, 0.2, 0.1],
            "mirror": "x",
            "center": [3, 0, 0],
        }
    )
    with pytest.raises(ValueError, match="共同跟随"):
        solve_asset(
            data,
            _PARAMS,
            [
                {"parent": "anchor", "child": "leaf"},
                {"child": "cap", "parent": "leaf", "kind": "follow"},
            ],
        )
