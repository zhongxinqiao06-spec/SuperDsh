"""连续体、实体身份、真实分叉和不可当作实物的表面特征。"""

import json
from copy import deepcopy

import pytest

from toolkits.studio_chat.craft_expectations import Expectations
from toolkits.studio_chat.craft_mounts import normalize_supports
from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_plan_checks import commitments, plan_issues
from toolkits.studio_chat.craft_plan_repair import DesignEdit, apply_design_edit, design_signature
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.craft_topology import topology_map
from toolkits.studio_chat.craft_topology_repair import (
    follow_split,
    propose_end_fit,
    synchronize_fit,
)
from toolkits.studio_chat.creative_session import CreativeSession, Record


def _part(key: str, **kw: object) -> Record:
    return {"id": key, "tier": "core", "shape": "单件", "profile": "volume", "faces": 64, **kw}


def _plan(*members: Record, **kw: object) -> Record:
    return validated_plan(dict(members=list(members), proportions="独立结构", **kw))


def _shape(*names: str) -> Structure:
    return Structure.model_validate(
        dict(
            forms=[
                dict(
                    id=name,
                    size=[10, 10, 10],
                    kind="free",
                    axis=[1, 0, 0],
                    cavity="none",
                    sections=[[0.1, 0.6], [0.5, 1], [0.9, 0.6]],
                )
                for name in names
            ],
            supports=[],
            branches=[],
        )
    )


def _requirements(*roles: str) -> Expectations:
    return Expectations.model_validate(
        dict(
            roles=[dict(id=k, feature="必要部件", core=True, count=1) for k in roles],
            relations=[dict(kind="touch", base=roles[0], members=list(roles[1:]))],
            ratios=[dict(left=roles[0], right=roles[0], dim="max", ref="min", low=1, high=6)],
        )
    )


def test_annotations_have_no_assembly_or_ratio_identity() -> None:
    props = [
        dict(kind="surface", label="发光纹理"),
        dict(kind="region", label="圆钝过渡", zone="end"),
    ]
    p = _plan(
        _part("unit", features=props), _part("end", joint="touch", parent="unit", continuous=True)
    )
    shape = _shape("unit", "end")
    report = topology_map(p, shape.model_dump())
    assert report["instances"] == 2 and report["bodies"] == 1
    assert [r["owner"] for r in report["features"]] == ["unit", "unit"]
    assert not plan_issues(p, shape, [])
    plain = _plan(_part("unit"), _part("end", joint="touch", parent="unit"))
    assert design_signature(p, shape) != design_signature(plain, shape)
    with pytest.raises(ValueError):
        _plan(*p["members"], joints=[dict(child="end", parent="发光纹理")])
    with pytest.raises(ValueError):
        apply_design_edit(p, shape, DesignEdit.model_validate({"members": [plain["members"][1]]}))


@pytest.mark.parametrize("shape", ["纯光效", "无实体装饰", "光晕", "外壳表面的发光点阵与光晕"])
def test_surface_without_physical_object_cannot_carry_parts(shape: str) -> None:
    with pytest.raises(ValueError):
        _plan(_part("s", shape=shape, features=[dict(kind="surface", label="粒子")]))
    assert _plan(_part("s", shape="发光的玻璃外罩"))["members"]


def test_light_trails_are_not_supports_and_do_not_hide_their_emitter() -> None:
    with pytest.raises(ValueError, match="光学轨迹"):
        _plan(_part("s", shape="发光装置后方延伸的蓝色粒子尾流，逐渐消失"))
    for text in ("投射光点尾迹的金属灯具", "粒子拖尾发生器", "高塔，塔顶形成的发光粒子尾迹"):
        assert _plan(_part("s", shape=text))["members"]


@pytest.mark.parametrize(
    "bad",
    [{"profile": "ring"}, {"count": 2}, {"tier": "detail"}, {"joint": "free"}, {"joint": "inside"}],
)
def test_continuous_joint_requires_one_to_one_solid_contact(bad: Record) -> None:
    with pytest.raises(ValueError):
        _plan(_part("body"), {**_part("arm", continuous=True, parent="body", joint="touch"), **bad})


def test_a_bearing_is_not_a_seam() -> None:
    p = _plan(_part("a"), _part("b", continuous=True, parent="a", joint="touch"))
    s = _shape("a", "b").model_dump()
    s["supports"] = [dict(load="b", bases=["a"])]
    assert "continuity" in [x["code"] for x in plan_issues(p, Structure.model_validate(s), [])]


@pytest.mark.parametrize(
    "claim", ["末端向左右分两叶", "分两支", "末端分三瓣", "水平分叉的扁片，左右各一叶"]
)
def test_clear_count_in_natural_language_is_binding(claim: str) -> None:
    rows = commitments(claim, _plan(_part("u")))
    assert len(rows) == 1 and rows[0]["count"] == (3 if "三" in claim else 2)


@pytest.mark.parametrize(
    "text",
    [
        "分两组",
        "不分两叶",
        "部分两叶重叠",
        "分两支撑面",
        "不分叉，左右各一叶",
        "两侧挂件",
        "区分两枝",
    ],
)
def test_non_branching_count_not_inferred(text: str) -> None:
    assert not commitments(text, _plan(_part("u")))


def _split() -> tuple[Record, Record, Structure, Expectations]:
    old = _plan(
        _part("body"),
        _part("end", tier="support", parent="body", joint="touch", shape="末端分两叶"),
    )
    p = _plan(
        _part("body"), *[_part(k, tier="support", parent="body", joint="touch") for k in ["a", "b"]]
    )
    shape = _shape("body").model_dump()
    shape["branches"] = [dict(root="body", arms=["a", "b"], count=2, sharedRoot=True)]
    n = _requirements("center", "leaf")
    n.roles[1].feature = "左右展开的两叶"
    n.roles[1].core = False
    return old, p, Structure.model_validate(shape), n


@pytest.mark.parametrize("bad", ["", "role", "shared", "mapping", "origin", "extra", "negative"])
def test_split_increases_count_only_with_independent_evidence(bad: str) -> None:
    old, p, t, n = _split()
    b = dict(center=["body"], leaf=["end"])
    if bad == "role":
        n.roles[1].feature = "一般附件"
    if bad == "negative":
        n.roles[1].feature = "不是左右两叶"
    if bad == "shared":
        t.branches[0].sharedRoot = False
    if bad == "mapping":
        b["leaf"] = ["body"]
    if bad == "origin":
        p["members"][1].pop("parent")
    if bad == "extra":
        old["members"].append(_part("other", parent="body"))
    c = commitments("", old)
    moved, updated, log = follow_split(old, p, t, c, n, b)
    assert bool(log) == (not bad) and n.roles[1].count == 1 and c[0]["id"] == "end"
    assert updated.roles[1].count == (1 if bad else 2)
    assert moved[0]["id"] == ("end" if bad else "body")


def test_adding_a_tighter_branch_check_is_allowed_but_removing_it_is_not() -> None:
    _, p, t, _ = _split()
    b = t.model_copy(deep=True)
    b.branches[0].opposedAxis = "x"
    b.branches[0].sharedRoot = False
    t.branches[0].opposedAxis = "x"
    edit = DesignEdit(branches=t.branches)
    assert apply_design_edit(p, b, edit)[1] == t
    with pytest.raises(ValueError):
        apply_design_edit(p, t, DesignEdit(branches=b.branches))


def test_support_proposal_preserves_raw_and_leaves_elongated_parts_alone() -> None:
    p = _plan(
        _part("plate"),
        _part("load", joint="touch", parent="plate"),
        joints=[dict(child="load", parent="plate", end="start")],
    )
    a = _shape("plate", "load").model_dump()
    a["supports"] = [dict(load="load", bases=["plate"])]
    shape = Structure.model_validate(a)
    result, changes = normalize_supports(p, shape)
    assert changes and result["joints"][0]["end"] == "body" and p["joints"][0]["end"] == "start"
    shape.forms[1].kind = "long"
    assert normalize_supports(p, shape) == (p, [])


def test_malformed_proposal_cannot_change_frozen_members_or_sizes() -> None:
    p = _plan(
        _part("left"),
        _part("right"),
        _part("joiner", profile="rod", parent="left", joint="touch"),
        joints=[
            dict(child="joiner", parent="left", end="start"),
            dict(child="joiner", parent="right", end="end"),
        ],
    )
    t = _shape("joiner", "left", "right")
    t.forms[0].size = [18, 4, 4]
    t.forms[0].kind = "long"
    needs = _requirements("joiner", "left", "right")
    b = {k: [k] for k in ("joiner", "left", "right")}
    original = deepcopy(p)
    edit: Record = dict(members=[dict(id="joiner", endFit="seat", faces=999999)], retire=["left"])
    candidate = propose_end_fit(p, t, needs, b, edit)
    assert candidate and p == original and candidate["members"][2]["faces"] == 64
    assert candidate["members"][2]["endFit"] == "seat"
    expanded = deepcopy(edit)
    fit: Record = dict(
        type="seat", start=dict(parent="left"), end=dict(parent="right", target="right")
    )
    expanded["members"][0]["endFit"] = fit
    assert propose_end_fit(p, t, needs, b, expanded) == candidate
    conflicts: list[Record] = [
        {"end": {"parent": "left"}},
        {"start": {"parent": "left", "target": "right"}},
        {"gap": 0.2},
        {"start": None},
        {"type": "face"},
    ]
    for bad in conflicts:
        expanded["members"][0]["endFit"] = {**fit, **bad}
        assert not propose_end_fit(p, t, needs, b, expanded)
    assert not propose_end_fit(p, t, needs, {**b, "right": ["left"]}, edit)
    assert not propose_end_fit(
        p, t, needs, b, dict(members=[{}, *edit["members"], *edit["members"]])
    )

    def mock(_: Record) -> Record:
        result = dict(proportions="统一中心", shapes={k: "实体" for k in b})
        return dict(
            model="deepseek-flash",
            choices=[dict(message=dict(content=json.dumps(result)), finish_reason="stop")],
        )

    result = synchronize_fit(CreativeSession("组合", mock), "sync", candidate, t)
    assert design_signature(result, t) == design_signature(candidate, t)
