"""合成方案验证核心身份拆分。旧原型的几何约束、外接关系和审计须与候选共同提交。"""

import json
from copy import deepcopy

import pytest

from toolkits.studio_chat.craft_lineage import validate_lineage
from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_plan_repair import (
    DesignEdit,
    apply_design_edit,
    design_signature,
    repair_plan,
)
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record


def _member(name: str, parent: str | None = None, **changes: object) -> Record:
    return {
        "id": name,
        "shape": "实心节段",
        "tier": "core",
        "show": True,
        "faces": 200,
        "profile": "rod",
        "parent": parent,
        "joint": "touch" if parent else "free",
        **changes,
    }


def _form(name: str) -> Record:
    return dict(
        id=name,
        kind="long",
        axis=[1, 0, 0],
        size=[6, 1, 1],
        cavity="none",
        sections=[[0.1, 1], [0.5, 1], [0.9, 1]],
    )


def _fixture(chain: bool = False) -> tuple[Record, Structure, Record]:
    features = [dict(label="末端波纹", kind="surface", zone="end")]
    parent = "stem"
    origin = _member("group", parent, count=1 if chain else 2, features=features)
    pin = _member("pin", "group", tier="detail")
    end = "start" if chain else "end"
    plan = validated_plan(
        dict(
            proportions="分段构件",
            members=[_member(parent), origin, pin],
            joints=[
                dict(child="group", parent=parent, end=end),
                dict(child="pin", parent="group", end="body"),
            ],
        )
    )
    targets = Structure.model_validate(
        dict(
            forms=[_form("stem"), _form("group")],
            branches=[] if chain else [dict(root=parent, arms=["group"], count=2, sharedRoot=True)],
            supports=[],
        )
    )
    targets.bind(plan)
    parts = ["segmentA", "segmentB"]
    edit: Record = dict(
        retire=["group"],
        lineage=[dict(source="group", parts=parts, kind="chain" if chain else "fork")],
        members=[
            _member(parts[0], parent, features=[] if chain else features),
            _member(parts[1], parts[0] if chain else parent, features=features),
            {**pin, "parent": parts[1]},
        ],
        forms=[_form(k) for k in parts],
        joints=[
            dict(child=parts[0], parent=parent, end=end),
            dict(child="pin", parent=parts[1], end="body"),
        ],
    )
    if chain:
        edit["chains"] = [dict(parts=parts, lengths=[6, 6], angles=[0])]
    else:
        edit["joints"].append(dict(child=parts[1], parent=parent, end=end))
        edit["branches"] = [
            dict(root=parent, arms=parts, count=2, sharedRoot=True, opposedAxis="z")
        ]
    return plan, targets, edit


@pytest.mark.parametrize("chain", [False, True])
def test_verified_split_retains_assembly_and_frozen_audit(chain: bool) -> None:
    p, t, raw = _fixture(chain)
    original = deepcopy((p, t, raw))
    history: list[Record] = []
    result, updated = apply_design_edit(p, t, DesignEdit.model_validate(raw), lineage=history)
    assert (p, t, raw) == original
    assert len(history) == 1
    assert history[0]["source"] == "group" and history[0]["parts"] == ["segmentA", "segmentB"]
    assert history[0]["before"] == design_signature(p, t)
    assert history[0]["after"] == design_signature(result, updated)
    assert {f.id for f in updated.forms} == {"stem", "segmentA", "segmentB"}
    assert "lineage" not in result and validated_plan(result) == result
    validate_lineage(result, updated, json.loads(json.dumps(history)))
    if chain:
        assert result["chains"] == raw["chains"]
        assert design_signature({**result, "chains": []}, updated) != history[0]["after"]
        with pytest.raises(ValueError, match="节段链"):
            apply_design_edit(result, updated, DesignEdit(chains=[]), lineage=history)
    else:
        assert updated.branches[0].arms == ["segmentA", "segmentB"]
    with pytest.raises(ValueError, match="外接点"):
        apply_design_edit(result, updated, DesignEdit(joints=[]), lineage=history)
    with pytest.raises(ValueError, match="复用"):
        reuse = DesignEdit.model_validate({"members": [_member("group", "stem", tier="detail")]})
        apply_design_edit(result, updated, reuse, lineage=history)
    assert len(history) == 1


@pytest.mark.parametrize(
    "failure",
    [
        "implicit",
        "drop",
        "same",
        "third",
        "reuse",
        "duplicate",
        "wrong_root",
        "duplicate_arms",
        "separate",
        "missing",
        "features",
        "off",
        "demote",
        "count",
        "wrong_end",
        "missing_end",
        "lose_pin",
        "wire",
        "support",
        "root_removed",
        "reversed",
    ],
)
def test_reject_partial_or_ambiguous_forks_without_committing(failure: str) -> None:
    p, t, raw = _fixture()
    if failure == "implicit":
        del raw["lineage"]
    elif failure == "drop":
        del raw["retire"]
    elif failure == "same":
        raw["lineage"][0]["parts"] = ["segmentA", "segmentA"]
    elif failure == "third":
        raw["lineage"][0]["parts"] = ["segmentA", "segmentB", "extra"]
    elif failure == "reuse":
        raw["lineage"][0]["parts"] = ["segmentA", "pin"]
    elif failure == "duplicate":
        raw["lineage"] *= 2
    elif failure == "wrong_root":
        raw["members"][1]["parent"] = "segmentA"
    elif failure == "duplicate_arms":
        raw["branches"][0]["arms"] = ["segmentA", "segmentA"]
    elif failure == "separate":
        t.branches.clear()
        raw["branches"][0]["sharedRoot"] = False
    elif failure == "missing":
        del raw["forms"][1]
    elif failure == "features":
        raw["members"][0]["features"] = []
    elif failure == "off":
        raw["members"][0]["show"] = False
    elif failure == "demote":
        raw["members"][0]["tier"] = "support"
        del raw["forms"][0]
    elif failure == "count":
        raw["members"][0]["count"] = 2
    elif failure == "wrong_end":
        raw["joints"][-1]["end"] = "start"
    elif failure == "missing_end":
        raw["joints"].pop()
    elif failure == "lose_pin":
        raw["members"].pop()
        raw["retire"].append("pin")
        del raw["joints"][1]
    elif failure == "wire":
        raw["joints"][1]["end"] = "auto"
    elif failure == "support":
        t = Structure.model_validate(
            {**t.model_dump(), "supports": [dict(load="group", bases=["stem"])]}
        )
        raw["supports"] = []
    elif failure == "root_removed":
        raw["retire"].append("stem")
    elif failure == "reversed":
        raw["branches"][0]["arms"] = ["segmentB", "segmentA"]
    before = deepcopy((p, t, raw))
    history: list[Record] = []
    with pytest.raises(ValueError):
        apply_design_edit(p, t, DesignEdit.model_validate(raw), lineage=history)
    assert not history and (p, t, raw) == before


def test_chain_must_preserve_attachment_order_and_direction() -> None:
    p, t, raw = _fixture(True)
    raw["chains"][0]["parts"] = ["segmentB", "segmentA"]
    with pytest.raises(ValueError, match="同序"):
        apply_design_edit(p, t, DesignEdit.model_validate(raw))
    raw["chains"][0]["parts"].reverse()
    raw["joints"].append(dict(child="segmentA", parent="segmentB", end="start"))
    with pytest.raises(ValueError, match="应以 end 连接"):
        apply_design_edit(p, t, DesignEdit.model_validate(raw))
    raw["joints"].pop()
    raw["members"][1]["parent"] = "stem"
    with pytest.raises(ValueError):
        apply_design_edit(p, t, DesignEdit.model_validate(raw))


def test_later_edits_cannot_retire_or_bypass_source_by_count() -> None:
    p, t, raw = _fixture()
    t.branches.clear()
    fewer = DesignEdit.model_validate({"members": [{**p["members"][1], "count": 1}]})
    with pytest.raises(ValueError, match="不可减少"):
        apply_design_edit(p, t, fewer)
    history: list[Record] = []
    plan, targets = apply_design_edit(p, t, DesignEdit.model_validate(raw), lineage=history)
    again = DesignEdit.model_validate(
        {
            "retire": ["segmentA"],
            "lineage": [dict(kind="fork", source="segmentA", parts=["group", "new"])],
        }
    )
    with pytest.raises(ValueError, match="重复拆解"):
        apply_design_edit(plan, targets, again, lineage=history)
    plan["members"][-1]["parent"] = "segmentA"
    with pytest.raises(ValueError, match="外接点"):
        validate_lineage(plan, targets, history)


def test_pose_and_prior_features_remain_frozen_after_an_unrelated_edit() -> None:
    p, t, raw = _fixture()
    vessel = _member("holder", profile="vessel")
    insert = _member(
        "item", "holder", joint="insert", insertPose=dict(depth=[0.2, 0.3], offset=[0, 0])
    )
    p = validated_plan({**p, "members": [*p["members"], vessel, insert]})
    t = Structure.model_validate(
        {
            **t.model_dump(),
            "forms": [
                *t.model_dump()["forms"],
                {**_form("holder"), "axis": [0, 1, 0], "size": [2, 6, 2], "cavity": "open"},
                _form("item"),
            ],
        }
    )
    history: list[Record] = []
    result, new = apply_design_edit(p, t, DesignEdit.model_validate(raw), lineage=history)
    p["members"][1]["features"][0]["label"] = "原始输入被改动"
    validate_lineage(result, new, history)
    assert history[0]["features"][0]["label"] == "末端波纹"
    assert (
        next(m for m in result["members"] if m["id"] == "item")["insertPose"]
        == insert["insertPose"]
    )
    altered = {**insert, "insertPose": dict(depth=[0.3, 0.4])}
    with pytest.raises(ValueError, match="插入姿态"):
        apply_design_edit(
            result, new, DesignEdit.model_validate(dict(members=[altered])), lineage=history
        )


def _session(*drafts: Record) -> CreativeSession:
    responses = iter(drafts)

    def reply(_: Record) -> Record:
        return dict(
            model="deepseek-flash",
            choices=[dict(finish_reason="stop", message=dict(content=json.dumps(next(responses))))],
        )

    return CreativeSession("合成结构测试", reply)


def test_rejected_attempt_and_duplicate_vote_leave_no_lineage() -> None:
    p, t, raw = _fixture()
    first = apply_design_edit(p, t, DesignEdit.model_validate(raw))
    history: list[Record] = []
    with pytest.raises(InvalidCandidate):
        repair_plan(
            _session(raw),
            "repair",
            p,
            t,
            {},
            {design_signature(*first)},
            attempts=1,
            lineage=history,
        )
    assert not history
    task = _session({**raw, "joints": []}, raw)
    revised = repair_plan(task, "repair", p, t, {}, set(), attempts=2, lineage=history)
    assert revised == first and task.calls == 2 and len(history) == 1
    assert repair_plan(_session(raw), "repair", p, t, {}, set(), attempts=1) == first
