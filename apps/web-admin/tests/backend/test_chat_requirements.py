"""造型前的独立结构核验。只使用合成装配草案和进程内 Flash 回执。"""

import json
from base64 import b64decode
from io import BytesIO

import pytest
from PIL import Image
from pydantic import ValidationError

from toolkits.studio_chat.craft_expectations import Expectations, infer_expectations
from toolkits.studio_chat.craft_plan import Blueprint
from toolkits.studio_chat.craft_requirements import requirement_issues
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.workspace import encode


def _role(key: str, count: int = 1, **changes: object) -> Record:
    return {"id": key, "feature": "独立构件 " + key, "count": count, "core": True, **changes}


def _ratio(left: str, right: str, low: float = 2, high: float = 2, **changes: object) -> Record:
    return {
        "left": left,
        "dim": "x",
        "right": right,
        "ref": "y",
        "low": low,
        "high": high,
        **changes,
    }


def _edge(kind: str, base: str = "root", *members: str) -> Record:
    return {"kind": kind, "base": base, "members": list(members) or ["pair"]}


def _brief(**changes: object) -> Record:
    return {
        "roles": [_role("root"), _role("pair", 2)],
        "relations": [_edge("touch")],
        "ratios": [_ratio("root", "root")],
        **changes,
    }


def _part(key: str, **changes: object) -> Record:
    return {"id": key, "shape": "独立建模", "tier": "core", "faces": 100, **changes}


def _issues(
    brief: Record,
    parts: list[Record],
    bindings: dict[str, list[str]],
    *,
    joints: list[Record] | None = None,
    branches: list[Record] | None = None,
    supports: list[Record] | None = None,
    cavities: dict[str, str] | None = None,
    sizes: dict[str, list[int]] | None = None,
) -> set[tuple[str, str]]:
    # 先走真实设计和截面校验，确保负例是独立核验发现的漏项。
    plan = Blueprint.model_validate(
        {"proportions": "按原型尺寸", "members": parts, "joints": joints or []}
    ).model_dump()
    forms = [
        {
            "id": m["id"],
            "kind": "long",
            "axis": [1, 0, 0],
            "size": (sizes or {}).get(m["id"], [8, 4, 2]),
            "sections": [[0.1, 0.5], [0.5, 1], [0.9, 0.5]],
            "cavity": (cavities or {}).get(m["id"], "none"),
        }
        for m in parts
        if m["tier"] == "core"
    ]
    targets = Structure.model_validate(
        {"forms": forms, "branches": branches or [], "supports": supports or []}
    )
    targets.bind(plan)
    errors = requirement_issues(plan, targets, Expectations.model_validate(brief), bindings)
    assert all(row["reason"].strip() for row in errors)
    return {(row["code"], row["id"]) for row in errors}


@pytest.mark.parametrize(
    "changes",
    [
        {"roles": []},
        {"roles": [_role("root"), _role("pair"), _role("pair")]},
        {"roles": [_role("root", core=False), _role("pair", core=False)]},
        {"roles": [_role("root"), _role("pair"), *[_role("r" + str(i)) for i in range(17)]]},
        {"roles": [_role("root"), _role("pair", 33)]},
        {"roles": [_role("root"), _role("pair", feature="  ")]},
        {"roles": [_role("root"), _role("pair", core=False, cavity="through")]},
        {"roles": [_role("root"), _role("pair", core="true")]},
        {"roles": [_role("root"), _role("pair", path="extra")]},
        {"relations": [_edge("fork", "root", "root")]},
        {"relations": [_edge("touch", "root", "pair", "pair")]},
        {"relations": [_edge("support", "ghost")]},
        {"relations": [_edge("support"), _edge("support")]},
        {"relations": [_edge("fork"), _edge("fork")]},
        {"roles": [_role("root"), _role("pair")], "relations": [_edge("fork")]},
        {"roles": [_role("root"), _role("pair")], "relations": [_edge("chain")]},
        {"ratios": []},
        {"ratios": [_ratio("root", "root", ref="x")]},
        {"ratios": [_ratio("root", "pair", low=3, high=1)]},
        {"ratios": [_ratio("root", "pair", low=0)]},
        {"ratios": [_ratio("root", "pair", high=float("inf"))]},
        {"roles": [_role("root"), _role("pair", core=False)], "ratios": [_ratio("root", "pair")]},
    ],
)
def test_reject_ambiguous_or_unmeasurable_templates(changes: Record) -> None:
    with pytest.raises(ValidationError):
        Expectations.model_validate(_brief(**changes))


def test_a_single_solid_needs_no_placeholder_relations() -> None:
    brief = _brief(roles=[_role("root")], relations=[])
    assert not _issues(brief, [_part("a")], {"root": ["a"]})


def test_ratio_cycle_and_implicit_max_min_are_checked_together() -> None:
    """三个区间分别非空，联合约束要求同一维度严格大于自身。"""
    edges = [_ratio("a", "b", ref="x"), _ratio("b", "c", ref="x")]
    raw = _brief(roles=[_role(k) for k in "abc"], relations=[], ratios=edges)
    edges.append(_ratio("c", "a", 0.25, 0.25, ref="x"))
    Expectations.model_validate(raw)
    edges[-1]["low"] = edges[-1]["high"] = 0.26
    with pytest.raises(ValidationError, match="不可同时满足"):
        Expectations.model_validate(raw)
    with pytest.raises(ValidationError, match="不可同时满足"):
        Expectations.model_validate(_brief(ratios=[_ratio("root", "root", dim="min", ref="max")]))


def _answer(data: Record) -> Record:
    item = {"finish_reason": "stop", "message": {"content": encode(data).decode()}}
    return {"model": "deepseek-flash", "choices": [item]}


@pytest.mark.parametrize("use_image", [False, True])
def test_blind_inference_only_receives_the_brief_and_reference(use_image: bool) -> None:
    """即使共用会话，上一轮分镜、计划与投票也不能夹带进独立请求或纠错消息。"""
    stream = BytesIO()
    Image.new("RGB", (10, 8), "#46addd").save(stream, "PNG")
    requests: list[Record] = []
    answers = iter([{"old": "OLD_VOTE"}, _brief(ratios=[]), _brief()])

    def send(request: Record) -> Record:
        requests.append(request)
        return _answer(next(answers))

    task = CreativeSession("只看原始题意", send, stream.getvalue() if use_image else None)
    task.ask("planning", "OLD_LENS", {"plan": "OLD_MEMBER"}, lambda _: None)
    assert infer_expectations(task) == Expectations.model_validate(_brief())
    assert task.calls == len(requests) == 3
    for i, req in enumerate(requests[1:]):
        assert "OLD_" not in encode(req).decode()
        assert [m["role"] for m in req["messages"]] == ["system", "user"]
        body = req["messages"][1]["content"]
        if use_image:
            assert len(body) == 3 and body[1]["text"] == "参考图"
            assert b64decode(body[2]["image_url"]["url"].split(",", 1)[1]) == task.reference
            body = body[0]["text"]
        assert json.loads(body.splitlines()[0]) == {"用户题意": task.brief, "画幅宽高比": "12:7"}
        assert ("上版内容" in body) == (i == 1)


def test_exhausted_blind_inference_cannot_return_a_partial_template() -> None:
    task = CreativeSession("结构核验", lambda _: _answer(_brief(roles=[])))
    with pytest.raises(InvalidCandidate, match="structure-brief"):
        infer_expectations(task, attempts=1)
    assert task.calls == 1


@pytest.mark.parametrize(
    ("mapping", "errors"),
    [
        ({"root": ["a"]}, {("role_keys", "roles"), ("missing_role", "pair")}),
        ({"root": ["a"], "pair": []}, {("missing_role", "pair")}),
        ({"root": ["a"], "pair": ["b", "ghost"]}, {("missing_role", "pair")}),
        ({"root": ["a"], "pair": ["a", "b"]}, {("reused_role", "pair")}),
        ({"root": ["a"], "pair": ["b", "b"]}, {("reused_role", "pair")}),
        ({"root": ["a"], "pair": ["b"]}, {("role_count", "pair")}),
        ({"root": ["a"], "pair": ["b", "c"]}, {("not_core", "pair")}),
    ],
)
def test_identity_coverage_is_disjoint_and_cannot_demote_core_parts(
    mapping: dict[str, list[str]], errors: set[tuple[str, str]]
) -> None:
    parts = [_part("a"), _part("b"), _part("c", tier="detail")]
    assert _issues(_brief(relations=[]), parts, mapping) == errors


@pytest.mark.parametrize("opening", ["through", "bowl", "none"])
def test_every_bound_core_part_must_match_an_explicit_opening(opening: str) -> None:
    brief = _brief(roles=[_role("root"), _role("pair", 2, cavity=opening)], relations=[])
    parts = [_part(k) for k in "abc"]
    mapping = {"root": ["a"], "pair": ["b", "c"]}
    cavities = {"b": opening, "c": opening}
    assert not _issues(brief, parts, mapping, cavities=cavities)
    cavities["c"] = "through" if opening == "none" else "none"
    assert _issues(brief, parts, mapping, cavities=cavities) == {("opening", "pair")}


@pytest.mark.parametrize("grouped", [True, False])
def test_a_pair_needs_two_instances_and_contact_on_both_sides(grouped: bool) -> None:
    keys = ["mirror"] if grouped else ["left", "right"]
    parts = [
        _part("a"),
        *[_part(k, parent="a", joint="touch", count=2 if grouped else 1) for k in keys],
    ]
    mapping = {"root": ["a"], "pair": keys}
    assert not _issues(_brief(), parts, mapping)
    parts[-1]["joint"] = "free"
    assert _issues(_brief(), parts, mapping) == {("relation_touch", "root")}


def test_fork_and_support_require_distinct_direct_structural_evidence() -> None:
    brief = _brief(
        roles=[_role("root"), _role("pair", 2), _role("legs", 2, core=False)],
        relations=[_edge("fork"), _edge("support", "root", "legs")],
    )
    parts = [
        _part("a"),
        _part("b", parent="a", joint="touch", count=2),
        _part("c", parent="a", joint="touch", count=2, tier="support"),
    ]
    mapping = {"root": ["a"], "pair": ["b"], "legs": ["c"]}
    expected = {("relation_fork", "root"), ("relation_support", "root")}
    assert _issues(brief, parts, mapping) == expected
    branches = [{"root": "a", "arms": ["b"], "count": 2}]
    supports = [{"load": "a", "bases": ["c"]}]
    assert not _issues(brief, parts, mapping, branches=branches, supports=supports)
    branches[0]["arms"], supports[0]["bases"] = ["c"], ["b"]
    assert _issues(brief, parts, mapping, branches=branches, supports=supports) == expected


def test_chain_requires_ordered_individual_connections() -> None:
    brief = _brief(relations=[_edge("chain")])
    parts = [
        _part("a"),
        _part("b", parent="a", joint="touch"),
        _part("c", parent="b", joint="touch"),
    ]
    mapping = {"root": ["a"], "pair": ["b", "c"]}
    expected = {("relation_chain", "root")}
    assert not _issues(brief, parts, mapping)
    assert _issues(brief, parts, {**mapping, "pair": ["c", "b"]}) == expected
    parts[2]["parent"] = "a"
    assert _issues(brief, parts, mapping) == expected
    parts[1]["count"] = 2
    assert _issues(brief, parts[:2], {**mapping, "pair": ["b"]}) == expected


def test_a_repeated_parent_prototype_is_not_a_shared_branch_root() -> None:
    with pytest.raises(ValidationError, match="独立绑定的根"):
        Expectations.model_validate(
            _brief(roles=[_role("root", 2), _role("pair", 2)], relations=[_edge("fork")])
        )
    brief = _brief(relations=[_edge("fork")])
    parts = [_part("a", count=2), _part("b", count=2, parent="a", joint="touch")]
    branches = [{"root": "a", "arms": ["b"], "count": 2}]
    mapping = {"root": ["a"], "pair": ["b"]}
    assert _issues(brief, parts, mapping, branches=branches) == {
        ("relation_fork", "root"),
        ("role_count", "root"),
    }


@pytest.mark.parametrize(("reference", "value"), [("min", 1.1), ("max", 0.8)])
def test_extrema_have_to_be_actual_dimensions(reference: str, value: float) -> None:
    ratios = [
        _ratio("root", "root", value, value, dim=dim, ref=reference) for dim in ("x", "y", "z")
    ]
    with pytest.raises(ValidationError, match="实际尺寸"):
        Expectations.model_validate(_brief(ratios=ratios))


def test_joint_via_intermediate_is_evidence_for_both_edges_but_not_for_a_shortcut() -> None:
    brief = _brief(roles=[_role("root"), _role("pair")])
    parts = [_part(k) for k in "abc"]
    joints = [{"child": "c", "parent": "a", "via": "b", "end": "start"}]
    for first, second in [("a", "b"), ("b", "c")]:
        assert not _issues(brief, parts, {"root": [first], "pair": [second]}, joints=joints)
    mapping = {"root": ["a"], "pair": ["c"]}
    assert _issues(brief, parts, mapping, joints=joints) == {("relation_touch", "root")}
    del joints[0]["via"]
    assert not _issues(brief, parts, mapping, joints=joints)


@pytest.mark.parametrize("kind", ["inside", "clearance"])
def test_containment_and_spacing_are_directional(kind: str) -> None:
    brief = _brief(roles=[_role("root"), _role("pair")], relations=[_edge(kind)])
    parts = [_part("a"), _part("b", parent="a", joint=kind)]
    mapping = {"root": ["a"], "pair": ["b"]}
    assert not _issues(brief, parts, mapping)
    expected = {("relation_" + kind, "root")}
    assert _issues(brief, parts, {"root": ["b"], "pair": ["a"]}) == expected
    parts[1]["joint"] = "touch"
    assert _issues(brief, parts, mapping) == expected


@pytest.mark.parametrize("kind", ["touch", "inside", "clearance"])
def test_all_base_prototypes_must_be_covered(kind: str) -> None:
    brief = _brief(roles=[_role("root", 2), _role("pair", 2)], relations=[_edge(kind)])
    mapping = {"root": ["a", "b"], "pair": ["c", "d"]}
    parts = [
        _part("a"),
        _part("b"),
        _part("c", parent="a", joint=kind),
        _part("d", parent="b", joint=kind),
    ]
    assert not _issues(brief, parts, mapping)
    parts[-1]["parent"] = "a"
    assert _issues(brief, parts, mapping) == {("relation_" + kind, "root")}


def test_ratios_within_a_group_use_each_prototypes_own_dimensions() -> None:
    brief = _brief(relations=[], ratios=[_ratio("pair", "pair", 4, 4, dim="max", ref="min")])
    parts = [_part(k) for k in "abc"]
    mapping = {"root": ["a"], "pair": ["b", "c"]}
    sizes = {"b": [8, 2, 4], "c": [16, 8, 4]}
    assert not _issues(brief, parts, mapping, sizes=sizes)
    sizes["c"] = [16, 8, 3]
    assert _issues(brief, parts, mapping, sizes=sizes) == {("role_ratio", "pair")}


def test_cross_group_ratios_include_off_diagonal_pairs_and_closed_bounds() -> None:
    # 对应件之比都为2，但跨组最小值和最大值分别为1和4。
    parts = [_part(k) for k in "abcd"]
    mapping = {"root": ["a", "b"], "pair": ["c", "d"]}
    sizes = {"b": [16, 8, 4], "d": [16, 8, 4]}
    ratio = _ratio("root", "pair", 1, 4)
    brief = _brief(roles=[_role("root", 2), _role("pair", 2)], relations=[], ratios=[ratio])
    assert not _issues(brief, parts, mapping, sizes=sizes)
    for low, high in [(1, 3), (1.5, 4)]:
        ratio.update(low=low, high=high)
        assert _issues(brief, parts, mapping, sizes=sizes) == {("role_ratio", "root")}
