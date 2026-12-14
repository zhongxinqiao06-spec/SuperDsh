"""造型前的独立核对和修订。合成回执不计作真实模型效果。"""

import json
from copy import deepcopy

import pytest

from toolkits.studio_chat import craft_subject
from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_plan_checks import commitments
from toolkits.studio_chat.craft_plan_forks import propose_forks
from toolkits.studio_chat.craft_plan_repair import DesignEdit, apply_design_edit, design_signature
from toolkits.studio_chat.craft_preflight import preflight
from toolkits.studio_chat.craft_subject import SubjectRejected, build_subject
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.workspace import encode, sha


def _part(key: str, **changes: object) -> Record:
    return {
        "id": key,
        "shape": "独立主体",
        "tier": "core",
        "faces": 501,
        "profile": "volume",
        **changes,
    }


def _plan(*additional: Record) -> Record:
    return validated_plan({"proportions": "明确结构", "members": [_part("body"), *additional]})


def _form(key: str = "body", **changes: object) -> Record:
    return {
        "id": key,
        "axis": [1, 0, 0],
        "kind": "long",
        "size": [12, 4, 4],
        "cavity": "none",
        "sections": [[0.1, 0.8], [0.5, 1], [0.9, 0.8]],
        **changes,
    }


def _targets(*forms: Record) -> Structure:
    return Structure.model_validate({"forms": [_form(), *forms], "branches": [], "supports": []})


def _brief(parts: int = 0) -> Record:
    roles = [dict(id="center", feature="一条主轴", core=True, count=1)]
    links = []
    if parts:
        roles.append(dict(id="extensions", feature="共根的两个末端", core=True, count=parts))
        links.append({"base": "center", "members": ["extensions"], "kind": "fork"})
    return {
        "roles": roles,
        "relations": links,
        "ratios": [
            {"left": "center", "dim": "x", "right": "center", "ref": "z", "low": 2, "high": 4}
        ],
    }


def _audit(*extensions: str, ok: bool = True) -> Record:
    return {
        "checks": {
            "anatomy": "主干沿横向延伸",
            "proportions": "宽为厚度三倍",
            "branches": "已逐件核对",
            "support": "无下部支撑",
            "openings": "无贯通孔",
        },
        "passed": ok,
        "bindings": {
            "center": ["body"],
            **({"extensions": list(extensions)} if extensions else {}),
        },
        "defects": [] if ok else ["存在重复构造，修正厚度"],
    }


def _task(
    *answers: Record, budget: int = 14, brief: str = "一座抽象雕塑"
) -> tuple[CreativeSession, dict[str, bytes], list[Record]]:
    files: dict[str, bytes] = {}
    inputs: list[Record] = []
    reply = iter(answers)

    def send(request: Record) -> Record:
        # 结构化输入后可能附有上一次格式纠错提示。
        inputs.append(json.JSONDecoder().raw_decode(request["messages"][1]["content"])[0])
        return {
            "model": "deepseek-flash",
            "choices": [{"message": {"content": json.dumps(next(reply))}, "finish_reason": "stop"}],
        }

    return (
        CreativeSession(brief, send, journal=files.__setitem__, budget=budget),
        files,
        inputs,
    )


def test_missing_branch_requires_real_revision_despite_model_approval() -> None:
    plan = _plan(_part("arm", joint="touch", parent="body"))
    targets = _targets(_form("arm"))
    original = deepcopy(plan)
    patch = {
        "members": [_part("second", parent="body", joint="touch")],
        "forms": [_form("second")],
        "branches": [{"root": "body", "arms": ["arm", "second"], "count": 2}],
    }
    task, files, inputs = _task(_brief(2), _audit("arm"), patch, _audit("arm", "second"))
    done = preflight(task, plan, targets)
    assert task.calls == 4 and done.decision["passed"]
    assert [b.count for b in done.targets.branches] == [2]
    assert not targets.branches and plan == original
    assert set(inputs[0]) == {"用户题意", "画幅宽高比"}
    assert not any(key in inputs[3] for key in ("实测约束冲突", "独立审查缺陷", "角色对应"))
    assert {r["code"] for r in inputs[2]["实测约束冲突"]} == {"role_count", "relation_fork"}
    assert done.decision["requirements"] == sha(files["structure-requirements.json"])
    assert done.decision["contract"] == sha(files["structure-candidate-2.json"])
    assert done.contract()["structure"] == done.targets.model_dump()
    done.plan["members"][0]["id"] = "tampered"
    with pytest.raises(ValueError, match="已被修改"):
        done.contract()


def test_blind_missing_single_role_requires_new_contract_and_measurable_solid() -> None:
    """合成盲推给出缺件，检查从空绑定到新增实体的闭环，不评价模型的发现率。"""
    plan, targets = _plan(), _targets()
    plan["members"][0]["shape"] = "水平握柄"
    needs = _brief()
    needs["roles"][0]["feature"] = "横向握持的锤柄"
    needs["roles"].append(dict(id="strike", feature="柄端竖直的敲击锤头", core=True, count=1))
    needs["relations"].append(dict(base="center", members=["strike"], kind="touch"))
    first, second = _audit(), _audit()
    first["bindings"]["strike"] = []  # 即便复核者误投通过，空绑定也必须阻断。
    second["bindings"]["strike"] = ["head"]
    form = _form("head", axis=[0, 1, 0], size=[4, 10, 4])
    member = _part("head", shape="长方体锤头", parent="body", joint="touch")
    task, files, inputs = _task(
        needs,
        first,
        {"members": [_part("body", shape="锤头已补齐")]},
        {"members": [member], "forms": [form]},
        second,
        brief="一把横放的木工锤",
    )
    result = preflight(task, plan, targets)
    assert inputs[0] == {"用户题意": "一把横放的木工锤", "画幅宽高比": "12:7"}
    original = json.loads(files["structure-original.json"])
    assert original == {"plan": plan, "structure": targets.model_dump()}
    assert all(s not in encode(original).decode() for s in ("锤头", "strike", "head"))
    assert inputs[1]["装配"] == plan and inputs[1]["结构"] == original["structure"]
    assert inputs[2]["角色对应"]["strike"] == []
    assert [(r["code"], r["id"]) for r in inputs[2]["实测约束冲突"]] == [("missing_role", "strike")]
    assert "structure-repair-1-1-invalid.json" in files
    assert task.calls == 5 and [r["passed"] for r in result.decision["history"]] == [False, True]
    contract = result.contract()
    assert result.decision["history"][1]["review"]["bindings"]["strike"] == ["head"]
    assert inputs[4]["独立清单"] == inputs[1]["独立清单"]
    assert inputs[4]["装配"] == contract["plan"]
    body, added = contract["plan"]["members"]
    assert body == plan["members"][0] and member.items() <= added.items()
    assert inputs[4]["结构"] == contract["structure"] == _targets(form).model_dump()

    # 固定同一握柄，分别测原稿、漏件、同名错误几何及按合同补齐的实心件。
    shared = dict(mesh="cube", material="ink")
    scene: Record = dict(
        width=160,
        height=120,
        camera=dict(eye=[0, 1, 16], target=[0, 0, 0]),
        materials=[dict(id="ink", color="#ac6b30")],
        meshes=[dict(id="cube", type="box")],
        objects=[dict(id="body", position=[0, 0, 0], scale=[12, 4, 4], **shared)],
    )
    assert not measure_core(scene, plan, targets)["issues"]
    revised, frozen = contract["plan"], Structure.model_validate(contract["structure"])
    missing = measure_core(scene, revised, frozen)
    assert missing["core"]["head"] == [] and any("head 缺少" in r for r in missing["issues"])
    head = dict(id="head", position=[8, 0, 0], scale=[4, 1, 4], **shared)
    scene["objects"].append(head)
    wrong = measure_core(scene, revised, frozen)
    assert wrong["core"]["head"] == ["head"]
    assert any("head" in r and "宽高深" in r for r in wrong["issues"])
    head["scale"] = [4, 10, 4]
    repaired = measure_core(scene, revised, frozen)
    assert not repaired["issues"] and repaired["core"] == {"body": ["body"], "head": ["head"]}
    assert {r["id"]: r["size"] for r in repaired["forms"]}["head"] == form["size"]


def test_ratio_veto_is_repaired_under_exact_budget() -> None:
    current = _targets()
    current.forms[0].size = [30, 4, 4]
    task, files, inputs = _task(_brief(), _audit(), {"forms": [_form()]}, _audit(), budget=6)
    approved = preflight(task, _plan(), current)
    assert approved.decision["passed"] and task.calls == 4
    assert inputs[2]["实测约束冲突"][0]["code"] == "role_ratio"
    assert approved.targets.forms[0].size == [12, 4, 4] and current.forms[0].size == [30, 4, 4]
    assert "structure-review-2-1.json" in files


@pytest.mark.parametrize("accept", [True, False])
def test_numeric_projection_still_requires_a_new_unbiased_review(accept: bool) -> None:
    plan = _plan(_part("extra"))
    targets = _targets(_form("extra"))
    targets.forms[0].size = [30, 4, 4]
    needs = _brief()
    needs["roles"].append(dict(id="other", feature="另一个物体", core=True, count=1))
    first, second = _audit(), _audit(ok=accept)
    for v in (first, second):
        v["bindings"]["other"] = ["extra"]
    task, files, inputs = _task(needs, first, second, budget=5)
    answer = preflight(task, plan, targets)
    assert answer.decision["passed"] is accept and task.calls == 3
    assert "structure-ratio-1.json" in files and "structure-review-2-1.json" in files
    assert targets.forms[0].size == [30, 4, 4] and answer.targets.forms[0].size != [30, 4, 4]
    assert inputs[1].keys() == inputs[2].keys()
    assert not any("repair" in f for f in files)


def test_review_rejection_cannot_be_ignored_or_retried_by_renaming() -> None:
    task, files, _ = _task(
        _brief(),
        _audit(ok=False),
        {"proportions": "仅润色"},
        {"members": [_part("body", shape="改名", faces=42)]},
    )
    failed = preflight(task, _plan(), _targets())
    assert not failed.decision["passed"] and task.calls == 4
    assert "structure-repair-1-2-invalid.json" in files
    assert "structure-review-2-1.json" not in files
    with pytest.raises(ValueError):
        failed.contract()


def test_missing_countersignature_stops_before_sculpt(monkeypatch: pytest.MonkeyPatch) -> None:
    plan = _plan()
    task, files, _ = _task(_brief(), plan, _targets().model_dump(), _audit(ok=False), budget=6)
    monkeypatch.setattr(craft_subject, "sculpt", lambda *a, **kw: pytest.fail("提前建模"))
    with pytest.raises(SubjectRejected) as err:
        build_subject(
            task,
            Lens.model_validate(
                {
                    "title": "视图",
                    "concept": "主体",
                    "rect": [100, 120, 960, 550],
                    "silhouette": "连续体",
                    "form": "assembly",
                    "motion": "rigid",
                    "horizonY": 320,
                    "groundY": 610,
                    "fov": 45,
                    "sky": "#221144",
                    "horizon": "#334455",
                    "fog": "#556677",
                    "extinction": 0,
                    "ambient": 0.3,
                    "sun": {"direction": [1, 1, 0]},
                    "bloom": 0,
                    "ground": "water",
                    "floorColor": "#333333",
                    "wave": 0,
                    "reflection": 0,
                }
            ),
        )
    assert not err.value.receipt["attempts"] and not err.value.receipt["environmentStarted"]
    assert err.value.receipt["preflight"] == sha(files["structure-decision.json"])
    assert not {"subject-contract.json", "core-targets.json", "space.json"}.intersection(files)


def test_three_distinct_rejections_stop_with_reproducible_receipts() -> None:
    task, files, _ = _task(
        _brief(),
        _audit(ok=False),
        {"forms": [_form(size=[13, 4, 4])]},
        _audit(ok=False),
        {"forms": [_form(size=[14, 4, 4])]},
        _audit(ok=False),
    )
    answer = preflight(task, _plan(), _targets())
    assert not answer.decision["passed"] and task.calls == 6
    assert len(answer.decision["history"]) == 3
    assert all(
        r["contract"] == sha(files[f"structure-candidate-{i + 1}.json"])
        for i, r in enumerate(answer.decision["history"])
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"passed": True, "defects": ["两件错接"]},
        {"bindings": {}},
        {"bindings": {"center": ["missing"]}},
        {"checks": {}},
        {"bindings": {"center": ["body", "body"]}},
        {"passed": False},
    ],
)
def test_invalid_review_fails_closed(bad: Record) -> None:
    vote = {**_audit(), **bad}
    task, _, _ = _task(_brief(), vote, vote)
    result = preflight(task, _plan(), _targets())
    assert not result.decision["passed"] and task.calls == 3


def test_invalid_extraction_and_timeout_are_distinct() -> None:
    task, files, _ = _task({}, {})
    assert not preflight(task, _plan(), _targets()).decision["passed"]
    assert "structure-candidate-1.json" not in files

    def timeout(_: Record) -> Record:
        raise TimeoutError("中断")

    interrupted, files, _ = _task()
    interrupted.send_once = timeout
    with pytest.raises(TimeoutError):
        preflight(interrupted, _plan(), _targets())
    assert interrupted.calls == 1 and "structure-decision.json" not in files


def _pair(**kwargs: object) -> tuple[Record, Structure]:
    part = _part("cap", parent="body", joint="touch", profile="sheet", shape="薄片对称分成两叶")
    plan = _plan({**part, **kwargs})
    return plan, _targets(_form("cap", kind="normal", axis=[0, 0, 1], size=[4, 1, 6]))


def test_single_symmetric_tip_is_split_and_handedness_locked() -> None:
    plan, original = _pair()
    task, _, inputs = _task(_brief(2), _audit("cap", "cap_pair"))
    accepted = preflight(task, plan, original)
    assert accepted.decision["passed"] and task.calls == 2
    assert inputs[1]["结构"]["branches"][0]["opposedAxis"] == "z"
    assert original.forms[-1].axis == [0, 0, 1] and not original.branches
    assert [m["faces"] for m in accepted.plan["members"]] == [501, 250, 251]
    assert all(f.axis == [0, 1, 0] and f.size == [4, 1, 3] for f in accepted.targets.forms[1:])
    with pytest.raises(ValueError, match="有向约束"):
        apply_design_edit(accepted.plan, accepted.targets, DesignEdit(branches=[]))


@pytest.mark.parametrize(
    "changes",
    [
        {"shape": "非对称分成两叶"},
        {"count": 2},
        {"joint": "inside"},
        {"profile": "volume"},
        {"shape": "缺少展开方向，分成两叶"},
    ],
)
def test_ambiguous_split_does_not_invent_two_sides(changes: Record) -> None:
    plan, t = _pair(**changes)
    t.forms[1].axis = [0, 1, 0]
    draft, updated, changeset = propose_forks(plan, t, commitments("", plan))
    assert not changeset and draft == plan and updated == t


@pytest.mark.parametrize(
    "edit",
    [
        {"retire": ["body"]},
        {"members": [_part("body", tier="detail")]},
        {"members": [_part("body", joint="touch", parent="absent")]},
        {"members": [_part("body"), _part("body")]},
        {"members": [_part("a", parent="b"), _part("b", parent="a")]},
        {"forms": [_form("ghost")]},
        {"members": [_part("new")]},
        {"retire": ["never"]},
    ],
)
def test_edit_failure_is_atomic(edit: Record) -> None:
    plan, t = _plan(), _targets()
    original = encode(plan), encode(t.model_dump())
    with pytest.raises(ValueError):
        apply_design_edit(plan, t, DesignEdit.model_validate(edit))
    assert original == (encode(plan), encode(t.model_dump()))


def test_only_actual_changes_produce_new_design_signature() -> None:
    plan, t = _pair()
    new = deepcopy(plan)
    new["members"].reverse()
    new["proportions"] = "修辞改变"
    other = t.model_copy(deep=True)
    other.forms.reverse()
    other.forms[0].axis = [0, 0, 5]
    assert design_signature(new, other) == design_signature(plan, t)
