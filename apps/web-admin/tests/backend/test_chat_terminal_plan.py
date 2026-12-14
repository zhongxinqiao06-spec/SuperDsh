"""双端装配候选只改变可核验端点的归属，缺少独立证据时不得撤销分叉。"""

from copy import deepcopy

import pytest

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_expectations import Expectations, Relation
from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.craft_terminal_plan import propose_joint_contact, propose_terminals
from toolkits.studio_chat.creative_session import Record


def _fixture() -> tuple[Record, Structure, Expectations]:
    plan = validated_plan(
        {
            "proportions": "中央轴与两端独立实体",
            "members": [
                dict(id="stem", tier="core", profile="rod", shape="中央直杆", faces=360),
                *[
                    dict(
                        id=key,
                        tier="core",
                        profile="volume",
                        parent="stem",
                        joint="touch",
                        shape="独立端体",
                        faces=720,
                    )
                    for key in ("a", "b")
                ],
            ],
            "joints": [
                dict(child="a", parent="stem", end="start"),
                dict(child="b", parent="stem", end="end"),
            ],
        }
    )
    targets = Structure.model_validate(
        {
            "forms": [
                dict(
                    id="stem",
                    axis=[1, 0, 0],
                    kind="long",
                    size=[4, 1, 1],
                    cavity="none",
                    sections=[[0.1, 1], [0.5, 1], [0.9, 1]],
                ),
                *[
                    dict(
                        id=key,
                        axis=[0, 1, 0],
                        kind="free",
                        size=[2, 2, 2],
                        cavity="none",
                        sections=[[0.1, 0.6], [0.5, 1], [0.9, 0.6]],
                    )
                    for key in ("a", "b")
                ],
            ],
            "branches": [dict(root="stem", arms=["a", "b"], count=2, opposedAxis="x")],
            "supports": [],
        }
    )
    needs = Expectations.model_validate(
        {
            "roles": [
                dict(id="stem", feature="连接两侧", count=1, core=True),
                dict(id="caps", feature="两侧独立实心体", count=2, core=True),
            ],
            "relations": [dict(kind="touch", base="stem", members=["caps"])],
            "ratios": [dict(left="stem", dim="max", right="caps", ref="max", low=1.5, high=2.5)],
        }
    )
    return plan, targets, needs


def test_proposal_keeps_original_and_both_signed_interfaces() -> None:
    plan, targets, needs = _fixture()
    before = deepcopy((plan, targets, needs))
    proposal, structure, notes = propose_terminals(plan, targets, [], needs)
    assert before == (plan, targets, needs)
    assert proposal["members"] == plan["members"]
    assert structure.forms == targets.forms and structure.branches == []
    assert notes[0]["removedBranch"] == targets.branches[0].model_dump()
    assert notes[0]["negative"] == "a" and notes[0]["positive"] == "b"
    assert proposal["joints"] == [
        dict(child="stem", parent="a", end="start", via=None),
        dict(child="stem", parent="b", end="end", via=None),
    ]
    assert propose_terminals(proposal, structure, [], needs) == (proposal, structure, [])
    proposal["members"][0]["shape"] = "新说明"
    structure.forms[0].size[0] = 8
    assert before == (plan, targets, needs)


def test_reverse_axis_and_explicit_chain_preserve_signed_attachments() -> None:
    plan, targets, needs = _fixture()
    targets.forms[0].axis = [-1, 0, 0]
    plan["joints"][0]["end"] = "end"
    plan["joints"][1]["end"] = "start"
    distinct = Expectations.model_validate(
        {
            "roles": [
                dict(id=key, feature="独立构件", count=1, core=True) for key in ("a", "stem", "b")
            ],
            "relations": [dict(kind="chain", base="b", members=["stem", "a"])],
            "ratios": [{**needs.ratios[0].model_dump(), "right": "a"}],
        }
    )
    proposal, _, notes = propose_terminals(plan, targets, [], distinct)
    assert notes[0]["negative"] == "a"
    assert [(j["parent"], j["end"]) for j in proposal["joints"]] == [("a", "end"), ("b", "start")]
    distinct.relations[0] = Relation(kind="chain", base="stem", members=["a", "b"])
    assert not propose_terminals(plan, targets, [], distinct)[2]
    distinct.relations[0] = Relation(kind="touch", base="stem", members=["b"])
    assert not propose_terminals(plan, targets, [], distinct)[2]


@pytest.mark.parametrize(
    "change",
    [
        "user_claim",
        "new_claim",
        "semantic",
        "tip_text",
        "role_text",
        "support",
        "swap",
        "same_end",
        "missing_end",
        "extra_edge",
        "via",
        "no_side",
        "different_side",
        "diagonal",
        "axisless",
        "too_short",
        "tip_axis",
        "tip_width",
        "tip_open",
        "tip_profile",
        "missing_role",
        "wrong_name",
        "wrong_count",
        "no_direct",
        "unconfirmed",
        "ratio",
        "unbound",
        "array",
        "unknown_claim",
        "external",
    ],
)
def test_ambiguous_or_protected_topology_is_untouched(change: str) -> None:
    plan, targets, needs = _fixture()
    claims: list[Record] = []
    if change == "user_claim":
        claims = [{"kind": "fork", "id": "stem", "count": 2, "evidence": "分为两枝"}]
    elif change == "new_claim":
        plan["proportions"] = "主体向两侧分出两枝"
    elif change == "semantic":
        needs.relations[0].kind = "fork"
    elif change == "tip_text":
        plan["members"][1]["shape"] = "从中间同根分岔"
    elif change == "role_text":
        needs.roles[0].feature = "构造分叉"
    elif change == "support":
        needs.relations[0].kind = "support"
    elif change == "swap":
        targets.branches[0].arms.reverse()
    elif change == "same_end":
        plan["joints"][1]["end"] = "start"
    elif change == "missing_end":
        plan["joints"].pop()
    elif change == "extra_edge":
        plan["joints"].append(dict(child="a", parent="b", end="body"))
    elif change == "via":
        plan["joints"][1]["via"] = "a"
    elif change == "no_side":
        targets.branches[0].opposedAxis = None
    elif change == "different_side":
        targets.branches[0].opposedAxis = "z"
    elif change == "diagonal":
        targets.forms[0].axis = [1, 0, 1]
    elif change == "axisless":
        targets.forms[0].kind = "free"
    elif change == "too_short":
        targets.forms[0].size = [1.6, 1, 1]
    elif change == "tip_axis":
        targets.forms[1].kind = "long"
    elif change == "tip_width":
        targets.forms[2].size = [2, 2, 3]
    elif change == "tip_open":
        targets.forms[1].cavity = "through"
    elif change == "tip_profile":
        plan["members"][2]["profile"] = "sheet"
    elif change == "missing_role":
        needs.roles.pop()
    elif change == "wrong_name":
        needs.roles[0].id = "other"
    elif change == "wrong_count":
        needs.roles[1].count = 3
    elif change == "no_direct":
        needs.relations.clear()
    elif change == "unconfirmed":
        needs.roles[1].core = False
    elif change == "ratio":
        needs.ratios[0].high = 1.6
    elif change == "unbound":
        plan["joints"][0]["child"] = "other"
    elif change == "array":
        plan["members"][1]["count"] = 2
    elif change == "unknown_claim":
        claims = [{}]
    elif change == "external":
        plan["members"].append(
            dict(id="extra", tier="detail", profile="volume", shape="附件", faces=40)
        )
    else:
        raise AssertionError(change)
    before = deepcopy((plan, targets, needs, claims))
    assert propose_terminals(plan, targets, claims, needs) == (plan, targets, [])
    assert before == (plan, targets, needs, claims)


def test_real_cylinder_ends_must_reach_the_correct_surfaces() -> None:
    plan, targets, needs = _fixture()
    scene: Record = dict(
        width=160,
        height=120,
        camera=dict(eye=[0, 0, 12], target=[0, 0, 0]),
        materials=[dict(id="ink", color="#aabbcc")],
        meshes=[
            dict(id="axis", type="cylinder", segments=24),
            dict(id="round", type="sphere", segments=24),
        ],
        objects=[
            dict(
                id="stem",
                mesh="axis",
                material="ink",
                position=[0, 0, 0],
                scale=[1, 4, 1],
                rotation=[0, 0, -90],
            ),
            *[
                dict(id=k, mesh="round", material="ink", position=[x, 0, 0], scale=[2, 2, 2])
                for k, x in (("a", -3), ("b", 3))
            ],
        ],
    )
    assert measure_core(scene, plan, targets)["issues"]
    proposal, revised, notes = propose_terminals(plan, targets, [], needs)
    measured = measure_core(scene, proposal, revised)
    assert notes and not measured["issues"]
    assert len(measured["joints"]["contacts"]) == 2
    assert all(r["satisfied"] for r in measured["joints"]["contacts"])
    scene["objects"][0]["rotation"] = [0, 0, 90]
    reverse = measure_core(scene, proposal, revised)
    assert reverse["issues"] and all(not r["satisfied"] for r in reverse["joints"]["contacts"])


def _contact_fixture() -> tuple[Record, Structure, Expectations, dict[str, list[str]]]:
    plan, targets, _ = _fixture()
    rod, a, b = plan["members"]
    a.update(parent=None, joint="free")
    rod.update(parent="a", joint="inside")
    plan["members"] = [a, rod, b]
    plan["joints"] = [
        dict(child="stem", parent="a", end="start"),
        dict(child="stem", parent="b", end="end"),
    ]
    targets.branches = []
    bindings = {"rod": ["stem"], "left": ["a"], "right": ["b"]}
    needs = Expectations.model_validate(
        {
            "roles": [dict(id=name, feature="独立构件", count=1, core=True) for name in bindings],
            "relations": [dict(kind="touch", base="rod", members=["left", "right"])],
            "ratios": [dict(left="left", dim="max", right="right", ref="max", low=0.9, high=1.1)],
        }
    )
    return validated_plan(plan), targets, needs, bindings


@pytest.mark.parametrize("axis", range(3))
def test_contact_candidate_only_changes_provable_joint(axis: int) -> None:
    plan, targets, needs, bindings = _contact_fixture()
    rod = targets.forms[0]
    rod.axis = [int(i == axis) for i in range(3)]
    rod.size = [4 if i == axis else 1 for i in range(3)]
    if axis:
        needs.relations = [
            Relation(kind="touch", base=key, members=["rod"]) for key in ("left", "right")
        ]
        plan["joints"].reverse()
    before = deepcopy((plan, targets, needs, bindings))
    proposal, notes = propose_joint_contact(plan, targets, needs, bindings)
    expected = deepcopy(plan)
    expected["members"][1]["joint"] = "touch"
    assert proposal == expected
    assert notes == [
        dict(
            id="stem",
            parent="a",
            axis="xyz"[axis],
            childSpan=4,
            parentSpan=2,
            before="inside",
            after="touch",
            ends=dict(start="a", end="b"),
        )
    ]
    assert propose_joint_contact(proposal, targets, needs, bindings) == (proposal, [])
    assert before == (plan, targets, needs, bindings)


@pytest.mark.parametrize(
    "fault",
    [
        "missing_touch",
        "chain",
        "inside",
        "clearance",
        "unknown",
        "missing",
        "reused",
        "swapped",
        "noncore",
        "no_end",
        "same_end",
        "same_parent",
        "via",
        "wrong_joint",
        "wrong_profile",
        "short",
        "equal",
        "diagonal",
        "wrong_axis",
        "inconsistent_ratio",
        "compound",
    ],
)
def test_contact_requires_both_direct_roles_and_unambiguous_world_span(fault: str) -> None:
    plan, targets, needs, bindings = _contact_fixture()
    rod = targets.forms[0]
    joint = plan["joints"][1]
    member = plan["members"][1]
    if fault == "missing_touch":
        needs.relations[0].members = ["left"]
    elif fault == "chain":
        needs.relations = [Relation(kind="chain", base="left", members=["rod", "right"])]
    elif fault in ("inside", "clearance"):
        needs.relations.append(
            Relation.model_validate(dict(kind=fault, base="left", members=["rod"]))
        )
    elif fault == "unknown":
        bindings["rod"] = ["old"]
    elif fault == "missing":
        bindings.pop("left")
    elif fault == "reused":
        bindings["left"] = ["b"]
    elif fault == "swapped":
        bindings.update(left=["stem"], rod=["a"])
    elif fault == "noncore":
        needs.roles[0].core = False
    elif fault == "no_end":
        plan["joints"].pop()
    elif fault == "same_end":
        joint["end"] = "start"
    elif fault == "same_parent":
        joint["parent"] = "a"
    elif fault == "via":
        joint["via"] = "a"
    elif fault == "wrong_joint":
        member["joint"] = "clearance"
    elif fault == "wrong_profile":
        member["profile"] = "volume"
    elif fault == "short":
        rod.size = [1.9, 1, 1]
    elif fault == "equal":
        rod.size = [2, 1, 1]
    elif fault == "diagonal":
        rod.axis = [1, 1, 0]
    elif fault == "wrong_axis":
        rod.axis = [0, 0, 1]
    elif fault == "inconsistent_ratio":
        needs.ratios[0].low = 1.05
    elif fault == "compound":
        _, _, needs = _fixture()
        bindings = {"stem": ["stem"], "caps": ["a", "b"]}
    before = deepcopy((plan, targets, needs, bindings))
    assert propose_joint_contact(plan, targets, needs, bindings) == (plan, [])
    assert before == (plan, targets, needs, bindings)
