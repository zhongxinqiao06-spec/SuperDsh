"""以明确的设计关系验证网格制作前的矛盾诊断。无需模型或实体几何。"""

import json
from copy import deepcopy
from math import hypot

import pytest

from toolkits.studio_chat.craft_plan import Blueprint
from toolkits.studio_chat.craft_relation_rules import relation_issues
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record


def _rules(
    *,
    overrides: dict[str, Record] | None = None,
    links: list[Record] | None = None,
    branches: dict[str, list[str]] | None = None,
    supports: dict[str, list[str]] | None = None,
    sizes: dict[str, list[float]] | None = None,
) -> list[Record]:
    members: dict[str, Record] = {
        k: {"id": k, "shape": "测试件", "tier": "core", **(overrides or {}).get(k, {})}
        for k in "abcde"
    }
    plan = Blueprint.model_validate(
        dict(proportions="挤出与支撑", members=list(members.values()), joints=links or [])
    ).model_dump()
    targets = Structure.model_validate(
        dict(
            forms=[
                dict(
                    id=k,
                    axis=[1, 0, 0],
                    kind="long",
                    size=(sizes or {}).get(k, [3, 1, 1]),
                    sections=[[0.1, 1], [0.5, 1], [0.9, 1]],
                    cavity="none",
                )
                for k, r in members.items()
                if r["tier"] == "core"
            ],
            branches=[
                dict(root=root, arms=arms, count=sum(members[k].get("count") or 1 for k in arms))
                for root, arms in (branches or {}).items()
            ],
            supports=[dict(load=load, bases=bases) for load, bases in (supports or {}).items()],
        )
    )
    targets.bind(plan)
    frozen = deepcopy((plan, targets))
    issues = relation_issues(plan, targets)
    assert frozen == (plan, targets)
    assert json.loads(json.dumps(issues, allow_nan=False)) == issues
    for row in issues:
        assert set(row) == {"code", "id", "reason"}
        assert row["id"] in members and "请" in row["reason"]
    return issues


def _edge(a: str, b: str, end: str = "start", via: str | None = None) -> Record:
    return dict(child=a, parent=b, end=end, via=via)


def test_shared_support_and_opposite_assembly_direction_do_not_create_a_load_loop() -> None:
    issues = _rules(
        overrides={"b": dict(parent="a", joint="touch"), "d": dict(parent="b", joint="touch")},
        supports={"a": ["b", "c"], "b": ["d"], "c": ["d"]},
        links=[_edge("a", "b"), _edge("a", "c"), _edge("d", "b"), _edge("d", "c")],
    )
    assert issues == []


def test_direct_and_indirect_load_loops_have_independent_witnesses() -> None:
    graph = {"a": ["b"], "b": ["c"], "c": ["a"], "d": ["e"], "e": ["d"]}
    found = _rules(supports=graph)
    assert found == _rules(supports=dict(reversed(graph.items())))
    assert [r["code"] for r in found] == ["support_cycle", "support_cycle"]
    assert "a → b → c → a" in found[0]["reason"]
    assert "d → e → d" in found[1]["reason"]


def test_extra_bases_and_repetition_do_not_hide_a_strict_vertical_cycle() -> None:
    found = _rules(
        overrides={"b": {"count": 4}}, supports={"a": ["b", "d"], "b": ["c"], "c": ["a", "e"]}
    )
    assert [r["code"] for r in found] == ["support_cycle"]


def test_branch_hierarchy_is_independent_of_contact_and_load_orientation() -> None:
    found = _rules(
        overrides={"b": dict(parent="a", joint="touch"), "d": dict(parent="c", joint="touch")},
        branches={"a": ["b", "c"], "b": ["d", "e"]},
        supports={"b": ["a"], "a": ["c"]},
        links=[_edge("a", "b"), _edge("a", "c"), _edge("d", "b"), _edge("d", "c", "end")],
    )
    assert found == []


def test_branch_cycle_is_not_an_ordinary_return_contact() -> None:
    found = _rules(branches={"a": ["b", "c"], "b": ["a", "d"]})
    assert [r["code"] for r in found] == ["branch_cycle"]
    assert _rules(branches={"a": ["b", "c"]}, links=[_edge("b", "a"), _edge("a", "b")]) == []


@pytest.mark.parametrize("count", [1, 3])
def test_two_roots_cannot_claim_the_same_branch_or_entire_repeated_group(count: int) -> None:
    found = _rules(overrides={"c": {"count": count}}, branches={"a": ["c", "d"], "b": ["c", "e"]})
    assert [(r["code"], r["id"]) for r in found] == [("branch_owner", "c")]


def test_only_a_branch_cannot_return_both_ends_to_its_root() -> None:
    links = [_edge("b", "a"), _edge("b", "a", "end")]
    assert _rules(links=links) == []
    assert _rules(links=links, branches={"a": ["b", "c"]})[0]["code"] == "branch_ends"
    links[1] = _edge("b", "a", "end", via="d")
    assert _rules(links=links, branches={"a": ["b", "c"]}) == []


@pytest.mark.parametrize(
    "conflict",
    [
        dict(links=[_edge("b", "a")]),
        dict(links=[_edge("a", "b", "body")]),
        dict(links=[_edge("b", "c", "end", "a")]),
        dict(links=[_edge("c", "b", "auto", "a")]),
        dict(supports={"a": ["b", "c"]}),
        dict(supports={"b": ["a"]}),
        dict(branches={"a": ["b", "c"]}),
        dict(branches={"b": ["a", "d"]}),
    ],
)
def test_clearance_excludes_each_type_of_direct_contact_in_either_direction(
    conflict: Record,
) -> None:
    found = _rules(overrides={"b": dict(parent="a", joint="clearance")}, **conflict)
    assert [(r["code"], r["id"]) for r in found] == [("clearance_touch", "b")]


def test_clearance_is_symmetric_for_paired_arrays_and_one_problem_is_reported_once() -> None:
    found = _rules(
        overrides={"a": {"count": 2}, "b": dict(parent="a", joint="clearance", count=2)},
        links=[_edge("b", "a"), _edge("a", "b", "body")],
        supports={"a": ["b"]},
    )
    assert len(found) == 1 and found[0]["code"] == "clearance_touch"


def test_via_path_only_requires_contact_with_immediate_neighbours() -> None:
    assert (
        _rules(
            overrides={"b": dict(parent="a", joint="clearance")},
            links=[_edge("a", "b", via="c"), _edge("a", "d", via="c")],
        )
        == []
    )


@pytest.mark.parametrize("end", ["start", "end"])
def test_same_independent_end_anchors_conflict_but_the_second_end_is_separate(end: str) -> None:
    links = [_edge("a", "b", end), _edge("a", "c", end)]
    found = _rules(links=links)
    assert found == _rules(links=links[::-1])
    assert len(found) == 1 and found[0]["code"] == "end_conflict" and end in found[0]["reason"]
    assert (
        _rules(
            links=[
                _edge("a", "b"),
                _edge("a", "c", "end"),
                _edge("a", "d", "body"),
                _edge("a", "e", "auto"),
            ]
        )
        == []
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"a": {"count": 2}},
        {"b": {"count": 2}},
        {"c": dict(joint="touch", parent="b")},
    ],
)
def test_unassigned_arrays_or_shared_seams_are_not_independent_hard_anchors(
    overrides: dict[str, Record],
) -> None:
    assert not _rules(overrides=overrides, links=[_edge("a", "b"), _edge("a", "c")])


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_single_core_inside_uses_the_most_permissive_scale_and_both_face_tolerances(
    axis: int,
) -> None:
    overrides = {"b": dict(parent="a", joint="inside", count=1)}
    sizes: dict[str, list[float]] = {"a": [8, 13, 5], "b": [2, 3, 1]}
    parent = sizes["a"]
    # 允许共同尺度变化。上限恰好接触两个外扩的父件边界，不应被浮点舍入误判。
    sizes["b"][axis] = 1.5**2 * (parent[axis] + 2 * 0.005 * hypot(*parent))
    assert not _rules(sizes=sizes, overrides=overrides)
    sizes["b"][axis] += 0.01
    found = _rules(sizes=sizes, overrides=overrides)
    assert [(r["code"], r["id"]) for r in found] == [("inside_size", "b")]
    assert "XYZ"[axis] + " 轴" in found[0]["reason"]


@pytest.mark.parametrize(
    "change",
    [
        {"a": {"count": 2}},
        {"b": {"count": 2}},
        {"a": {"tier": "support"}},
        {"b": {"tier": "detail"}},
    ],
)
def test_inside_is_not_extrapolated_from_one_prototype_or_unmeasured_detail(
    change: dict[str, Record],
) -> None:
    options: dict[str, Record] = {"b": dict(parent="a", joint="inside")}
    for key, values in change.items():
        options.setdefault(key, {}).update(values)
    assert not _rules(overrides=options, sizes={"b": [50, 20, 40]})


def test_inside_allows_boundary_contact_and_free_members_do_not_require_clearance() -> None:
    assert not _rules(
        overrides={"b": dict(parent="a", joint="inside"), "c": dict(parent="a", joint="free")},
        links=[_edge("b", "a"), _edge("a", "c")],
    )
