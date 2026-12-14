"""世界骨架的几何不变量、共根接触、冲突保留和次序独立性。"""

import json
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_rig_geometry import reach_path, separation
from toolkits.studio_chat.craft_rig_solver import solve_rig
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record


def _pair() -> tuple[Record, Structure, Record]:
    plan: Record = {
        "members": [
            {"id": "a", "tier": "core"},
            {"id": "b", "tier": "core", "parent": "a", "joint": "touch"},
        ],
        "chains": [dict(parts=["a", "b"], lengths=[3, 4])],
    }
    t = Structure.model_validate(
        dict(
            forms=[
                dict(
                    id=k,
                    axis=[1, 0, 0],
                    size=[v, 1, 0.6],
                    kind="long",
                    sections="constant",
                    cavity="none",
                )
                for k, v in [("a", 3), ("b", 4)]
            ],
            branches=[],
            supports=[],
        )
    )
    return (
        plan,
        t,
        {
            "a": {"center": [0, 0, 0], "start": [0, 0, 0]},
            "b": {"center": [4, 0, 0], "end": [3, 4, 0]},
        },
    )


def test_right_angle_reach_exact_and_nonmutating() -> None:
    plan, t, anchors = _pair()
    frozen = deepcopy((plan, t, anchors))
    result = solve_rig(plan, t, anchors)
    assert result == json.loads(json.dumps(result, allow_nan=False))
    assert not result["issues"]
    assert (plan, t, anchors) == frozen
    parts = result["parts"]
    assert parts["a"]["radius"] == [0.5, 0.3]
    assert parts["a"]["end"] == pytest.approx([3, 0, 0])
    assert parts["b"]["start"] == pytest.approx(parts["a"]["end"])
    assert parts["b"]["end"] == pytest.approx([3, 4, 0])
    assert result["chains"][0]["angles"] == pytest.approx([90])
    assert result["chains"][0]["axisDeviation"] == pytest.approx([0, 90])
    assert result["chains"][0]["anchorError"] < 1e-7


@pytest.mark.parametrize(
    "goal,valid", [(1, True), (5, True), (7, True), (8, False), (0, False), (0.2, False)]
)
def test_collinear_limits_and_unreachable(goal: float, valid: bool) -> None:
    plan, t, anchors = _pair()
    anchors["b"]["end"] = [goal, 0, 0]
    result = solve_rig(plan, t, anchors)
    assert bool(result["issues"]) != valid
    assert result["chains"][0]["lengths"] == pytest.approx([3, 4])
    assert result["chains"][0]["maxJointError"] < 1e-7
    assert result["parts"]["a"]["start"] == [0, 0, 0]


def test_floating_chain_preserves_axis_and_both_center_preferences() -> None:
    plan, t, anchors = _pair()
    del anchors["a"]["start"], anchors["b"]["end"]
    result = solve_rig(plan, t, anchors)
    assert result["parts"]["a"]["center"] == pytest.approx([0.25, 0, 0])
    anchors["b"]["start"] = [0, 1, 2]
    result = solve_rig(plan, t, anchors)
    assert result["parts"]["a"]["start"] == pytest.approx([-3, 1, 2])
    assert result["parts"]["b"]["end"] == pytest.approx([4, 1, 2])


def test_contradictory_explicit_bend_and_pin() -> None:
    plan, t, anchors = _pair()
    plan["chains"][0]["angles"] = [0]
    assert any("折角" in s for s in solve_rig(plan, t, anchors)["issues"])
    anchors["a"]["end"] = [3, 0, 0]
    anchors["b"]["start"] = [4, 0, 0]
    assert any("矛盾" in s for s in solve_rig(plan, t, anchors)["issues"])


@pytest.mark.parametrize(
    "wrong",
    [
        {},
        {"center": [True, 0, 0]},
        {"center": [np.inf, 0, 0]},
        {"center": [0, float("nan"), 3]},
        {"center": [0, 0, 0], "extra": 3},
        {"center": [0, 0, 0], "radius": [0, 1]},
    ],
)
def test_invalid_anchor(wrong: Record) -> None:
    plan, t, anchors = _pair()
    anchors["a"] = wrong
    with pytest.raises(ValueError):
        solve_rig(plan, t, anchors)


def test_fork_and_two_terminal_supports_share_nodes() -> None:
    keys = ["post", "x", "y", "l", "r"]
    parent = [None, "post", "post", "x", "y"]
    plan: Record = dict(
        members=[
            dict(id=k, tier="core", parent=p, joint="touch" if p else "free")
            for k, p in zip(keys, parent, strict=True)
        ]
    )
    t = Structure.model_validate(
        dict(
            forms=[
                dict(
                    id=k,
                    axis=axis,
                    size=size,
                    kind="long" if i < 3 else "free",
                    sections="constant",
                    cavity="none",
                )
                for i, (k, axis, size) in enumerate(
                    zip(
                        keys,
                        [[0, 1, 0], [-1, 0, 0], [1, 0, 0], [0, 1, 0], [0, 1, 0]],
                        [[1, 6, 1], [3, 1, 1], [3, 1, 1], [2, 2, 2], [2, 2, 2]],
                        strict=True,
                    )
                )
            ],
            branches=[dict(root="post", arms=["x", "y"], count=2, sharedRoot=True, fused=True)],
            supports=[dict(load="l", bases=["x"]), dict(load="r", bases=["y"])],
        )
    )
    anchors: Record = {k: dict(center=[0, 0, 0]) for k in keys}
    anchors["post"]["start"] = [0, 0, 0]
    result = solve_rig(plan, t, anchors)
    assert not result["issues"]
    p = result["parts"]
    assert p["post"]["end"] == p["x"]["start"] == p["y"]["start"] == [0, 6, 0]
    assert p["l"]["center"] == [-3, 7, 0]
    assert p["r"]["center"] == [3, 7, 0]
    assert [r["gap"] for r in result["contacts"]] == pytest.approx([0] * 4)
    anchors["l"]["start"] = [0, 0, 0]
    blocked = solve_rig(plan, t, anchors)
    assert blocked["issues"]
    assert blocked["parts"]["l"]["start"] == [0, 0, 0]


@pytest.mark.parametrize("locked", [False, True])
def test_coincident_independent_chains(locked: bool) -> None:
    plan, t, anchors = _pair()
    for key in ("a", "b"):
        anchors[key].pop("end", None)
        if not locked:
            anchors[key].pop("start", None)
    for k in ("a", "b"):
        anchors[k + "2"] = deepcopy(anchors[k])
    plan["members"].extend(
        [dict(id="a2", tier="core"), dict(id="b2", tier="core", parent="a2", joint="touch")]
    )
    plan["chains"].append(dict(parts=["a2", "b2"], lengths=[3, 4]))
    t.forms.extend([f.model_copy(update={"id": f.id + "2"}) for f in t.forms])
    result = solve_rig(plan, t, anchors)
    assert not result["issues"]
    assert bool(result["collisions"]) == locked
    assert all(r["maxJointError"] < 1e-7 for r in result["chains"])
    assert result["iterations"] <= 8


@pytest.mark.parametrize("count", list(range(2, 9)))
def test_seeded_reach_shell(count: int) -> None:
    rng = np.random.default_rng(614 + count)
    for _ in range(25):
        lengths = rng.uniform(0.1, 10, count)
        d = rng.uniform(max(0, 2 * lengths.max() - lengths.sum()), lengths.sum())
        start = rng.normal(size=3)
        goal = start + np.array([d, 0.0, 0.0])
        axes = rng.normal(size=(count, 3))
        axes /= np.linalg.norm(axes, axis=1)[:, None]
        points, error = reach_path(start, goal, lengths, axes, rng.normal(size=(count, 3)))
        assert not error
        assert points[-1] == pytest.approx(goal, abs=1e-7)
        assert np.linalg.norm(np.diff(points, axis=0), axis=1) == pytest.approx(lengths, abs=1e-7)


def test_endpoint_and_parallel_distance() -> None:
    a = np.array([[0.0, 0.0, 0.0], [4.0, 0.0, 0.0]])
    b = np.array([[1.0, 3.0, 0.0], [2.0, 3.0, 0.0]])
    assert separation(a, b)[0] == pytest.approx(3)
    c = np.array([[2.0, 2.0, 0.0], [4.0, 4.0, 0.0]])
    assert separation(a, c)[0] == pytest.approx(2)
    with pytest.raises(ValueError):
        separation(a, np.zeros((2, 3)))


@pytest.mark.parametrize("protected", ["none", "pin", "joint", "distant", "nested", "overlap"])
def test_attach_tip_and_side_respects_assembly(protected: str) -> None:
    plan: Record = {
        "members": [
            dict(id="shaft", tier="core", profile="rod"),
            dict(id="cap", tier="core", parent="shaft", joint="touch"),
            dict(id="fin", tier="core", parent="shaft", joint="touch"),
        ]
    }
    t = Structure.model_validate(
        dict(
            forms=[
                dict(id=k, axis=axis, size=size, kind=kind, cavity="none", sections="constant")
                for k, axis, size, kind in [
                    ("shaft", [0, 1, 0], [2, 20, 2], "long"),
                    ("cap", [0, 1, 0], [4, 4, 4], "free"),
                    ("fin", [1, 0, 0], [6, 2, 1], "long"),
                ]
            ],
            branches=[],
            supports=[],
        )
    )
    anchors: Record = dict(
        shaft=dict(center=[0, 0, 0]), cap=dict(center=[0, 14, 0]), fin=dict(center=[6, 3, 0])
    )
    if protected == "pin":
        anchors["cap"]["start"] = [0, 12, 0]
    if protected == "joint":
        plan["joints"] = [dict(child="cap", parent="shaft", end="body")]
    if protected == "distant":
        anchors["cap"]["center"] = [0, 60, 0]
    if protected == "nested":
        plan["members"].append(dict(id="marker", tier="detail", parent="cap", joint="touch"))
    if protected == "overlap":
        anchors["cap"]["center"] = [0, 11, 0]
    rig = solve_rig(plan, t, anchors)
    assert not rig["issues"]
    parts = rig["parts"]
    assert parts["shaft"]["center"] == [0, 0, 0]
    if protected == "none":
        assert parts["cap"]["center"] == [0, 12, 0] and parts["fin"]["start"] == [1, 3, 0]
        assert len(rig["contacts"]) == 2 and all(c["kind"] == "attachment" for c in rig["contacts"])
    else:
        assert parts["cap"]["center"] == anchors["cap"]["center"]


def test_projected_length_does_not_absorb_diameter() -> None:
    plan: Record = dict(members=[dict(id="rod", tier="core", profile="rod")])
    t = Structure.model_validate(
        dict(
            forms=[
                dict(
                    id="rod",
                    axis=[3, 4, 0],
                    kind="long",
                    size=[7.6, 9.2, 2],
                    sections="constant",
                    cavity="none",
                )
            ],
            branches=[],
            supports=[],
        )
    )
    row: Record = dict(center=[0, 0, 0], radius=[1, 1], length=10)
    result = solve_rig(plan, t, {"rod": row})
    assert result["parts"]["rod"]["end"] == pytest.approx([3, 4, 0])
    invalid: list[Record] = [dict(length=12), dict(length=-2), dict(start=[0, 0, 0], end=[2, 2, 0])]
    for extra in invalid:
        with pytest.raises(ValueError):
            solve_rig(plan, t, {"rod": {**row, **extra}})
    other, shape, a = _pair()
    a["a"]["length"] = 3
    with pytest.raises(ValueError):
        solve_rig(other, shape, a)


def test_shared_chain_prefix_and_anchor_lock() -> None:
    plan, t, anchors = _pair()
    plan["members"].append(dict(id="c", tier="core", joint="touch", parent="a"))
    plan["chains"].append(dict(parts=["a", "c"], lengths=[3, 4]))
    t.forms.append(t.forms[-1].model_copy(update={"id": "c"}))
    anchors["c"] = dict(center=[3, -2, 0], end=[3, -4, 0])
    result = solve_rig(plan, t, anchors)
    assert not result["issues"]
    p = result["parts"]
    assert p["a"]["end"] == pytest.approx(p["b"]["start"])
    assert p["a"]["end"] == pytest.approx(p["c"]["start"])
    assert p["c"]["end"] == pytest.approx([3, -4, 0])
