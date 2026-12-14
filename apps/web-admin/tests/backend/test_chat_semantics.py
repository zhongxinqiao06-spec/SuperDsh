"""合成装配体核查几何证据、局部修复与原稿保护。"""

import json
from copy import deepcopy

import pytest

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_identity import identity_report, resolve_plan
from toolkits.studio_chat.craft_inspection import guard_form, inspect_form
from toolkits.studio_chat.craft_plan import Blueprint
from toolkits.studio_chat.craft_remodel import remodel, safeguards
from toolkits.studio_chat.craft_semantics import refine_assembly, semantic_report
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import joint_gaps


def _task(log: dict[str, bytes]) -> CreativeSession:
    def fail(_: Record) -> Record:
        raise AssertionError("结构复核不能请求模型")

    return CreativeSession("合成零件", fail, journal=log.__setitem__)


def _scene() -> Record:
    return {
        "camera": {"eye": [0, 0, 10], "target": [0, 0, 0]},
        "width": 240,
        "height": 140,
        "materials": [{"id": "ink", "color": "#47323b"}],
        "meshes": [{"id": "cube", "type": "box"}],
        "objects": [
            {"id": key, "position": [x, 0, 0], "mesh": "cube", "material": "ink"}
            for key, x in [("root", 0), ("child", 1.12)]
        ],
    }


def _design(joint: str = "touch") -> Record:
    return Blueprint.model_validate(
        {
            "proportions": "测试装配",
            "members": [
                {"id": "root", "shape": "主件", "show": True},
                {"id": "child", "shape": "副件", "parent": "root", "joint": joint, "show": True},
            ],
        }
    ).model_dump()


def _lens() -> Lens:
    return Lens.model_validate(
        dict(
            title="装配",
            concept="对接",
            rect=[100, 80, 1100, 620],
            silhouette="连续",
            form="assembly",
            motion="rigid",
            horizonY=350,
            groundY=620,
            fov=45,
            sky="#111111",
            horizon="#223344",
            fog="#443322",
            extinction=0,
            ambient=0.3,
            sun={"direction": [1, 1, 0]},
            bloom=0,
            ground="solid",
            floorColor="#aaaaaa",
            wave=0,
            reflection=0,
        )
    )


def test_unbound_overlap_vetoes_topology_even_when_ids_change() -> None:
    """数组与同形独立件共用起点时，即使新件未绑定身份也能拒绝重构。"""
    scene = _scene()
    first = inspect_form(scene, _design(), None, _lens().rect)
    scene["arrays"] = [{**scene["objects"][0], "id": "repeated", "count": 2, "step": [0, 1.5, 0]}]
    other = inspect_form(scene, _design(), None, _lens().rect)
    assert other["coincident"] == [["root", "repeated.0.0"]]
    assert any("重叠" in reason for reason in guard_form(first, other))
    assert not guard_form(other, first)


def test_gap_follows_complete_layer_and_preserves_input() -> None:
    scene = _scene()
    scene["objects"].append({**scene["objects"][1], "id": "ornament", "position": [2.12, 0, 0]})
    plan = _design()
    old = deepcopy(scene)
    log: dict[str, bytes] = {}
    new = refine_assembly(_task(log), _lens(), plan, scene)
    assert scene == old
    assert json.loads(log["semantic-repair.json"])["changed"]
    assert max(joint_gaps(new, [("child", "root"), ("child", "ornament")])) < 1e-5
    assert not semantic_report(plan, new)["issues"]


def test_object_crossing_air_gap_prevents_layer_shift() -> None:
    scene = _scene()
    scene["objects"].append({**scene["objects"][1], "id": "brace", "position": [0.51, 1, 0]})
    log: dict[str, bytes] = {}
    assert refine_assembly(_task(log), _lens(), _design(), scene) is scene
    event = json.loads(log["semantic-repair.json"])
    assert event["before"]["blockers"] and "空带" in event["attempts"][0]["reason"]


@pytest.mark.parametrize("reverse", [True, False])
def test_basin_recovers_signed_curvature_without_moving_lip(reverse: bool) -> None:
    scene = _scene()
    scene["objects"] = scene["objects"][:1]
    plan = _design()
    plan["members"] = plan["members"][:1]
    plan["members"][0]["profile"] = "basin"
    profile = [[1, 0], [0.5, 0.3], [0, 0.6]] if reverse else [[0, 0], [0.5, 0.3], [1, 0.6]]
    scene["meshes"] = [{"id": "cube", "type": "lathe", "profile": profile}]
    new = refine_assembly(_task({}), _lens(), plan, scene)
    curve = new["meshes"][0]["profile"]
    assert curve[0] == profile[0] and curve[-1] == profile[-1]
    assert not semantic_report(plan, new)["issues"]
    assert scene["meshes"][0]["profile"] == profile


def test_shape_does_not_guess_opening_or_overwrite_shared_asset() -> None:
    scene = _scene()
    plan = _design("free")
    plan["members"][0]["profile"] = "basin"
    assert semantic_report(plan, scene)["blockers"]
    assert refine_assembly(_task({}), _lens(), plan, scene) is scene
    scene["meshes"] = [{"id": "cube", "type": "lathe", "profile": [[0, 0], [1, 0.5]]}]
    assert refine_assembly(_task({}), _lens(), plan, scene) is scene


def test_non_contact_contracts_and_count_are_separate_from_gap_metrics() -> None:
    scene = _scene()
    plan = _design("inside")
    assert {r["code"] for r in semantic_report(plan, scene)["issues"]} == {"outside"}
    scene["objects"][1]["position"] = [0, 0, 0]
    plan = _design("clearance")
    plan["members"][0].update(count=4, profile="ring")
    report = semantic_report(plan, scene)
    assert report["pairs"] == 0 and report["clearancePairs"] == 1
    assert {r["code"] for r in report["issues"]} == {"count", "ring", "duplicate", "clearance"}


def test_equal_array_pairing_requires_unique_geometric_evidence_and_complete_membership() -> None:
    scene = _scene()
    plan = _design()
    for m in plan["members"]:
        m["count"] = 2
    scene["objects"][1]["position"] = [1, 2, 0]
    scene["arrays"] = [
        {**scene["objects"][0], "count": 2, "step": [0, 2, 0]},
        {**scene["objects"][1], "count": 2, "step": [0, -2, 0]},
    ]
    scene["objects"] = []
    tracked = resolve_plan(_task({}), plan, scene)
    assert identity_report(tracked, scene)["pairs"] == [
        ["child.0.0", "root.0.1"],
        ["child.0.1", "root.0.0"],
    ]
    scene["arrays"][1]["count"] = 1
    assert not identity_report(tracked, scene)["pairs"]
    scene["arrays"][1]["count"] = 2
    scene["arrays"][1]["position"] = [1, 1, 0]
    assert not identity_report(resolve_plan(_task({}), plan, scene), scene)["pairs"]


def test_missing_and_merged_are_never_reported_as_stable_contact() -> None:
    scene = _scene()
    plan = _design()
    scene["objects"].pop()
    plan["identity"] = [
        {"id": "root", "status": "direct", "instances": ["root"]},
        {"id": "child", "status": "merged", "containedIn": "root", "instances": []},
    ]
    report = semantic_report(plan, scene)
    assert report["pairs"] == 0 and report["concerns"]
    assert {r["code"] for r in report["issues"]} == {"merged", "unverified"}


def _remodel_session(
    log: dict[str, bytes], *, approve: bool = True, budget: int = 14, invalid: bool = False
) -> CreativeSession:
    """用合成受控回执验证几何复检与匿名投票的提交语义。"""
    from base64 import b64encode

    def send(payload: Record) -> Record:
        result: Record
        if "rebuild-proposal.png" in log:
            frames = payload["messages"][1]["content"]
            assert len([f for f in frames if f.get("type") == "image_url"]) == 4
            chosen = log["rebuild-proposal.png" if approve else "rebuild-source.png"]
            a = next(f for f in frames if f.get("text") == "A")
            first = frames[frames.index(a) + 1]["image_url"]["url"]
            result = {
                "choice": "A" if first.endswith(b64encode(chosen).decode()) else "B",
                "reason": "观察断缝和原接点",
                "passed": False,
                "remaining": ["检查材质"],
            }
        else:
            contents = json.loads(payload["messages"][1]["content"][0]["text"].split("\n")[0])
            assert contents["当前世界空间"]["editable"] == ["child"]
            result = {
                "reason": "接合已断开的两件",
                "pieces": [
                    {
                        "id": "root" if invalid else "child",
                        "kind": "box",
                        "at": [0, 1.06, 0],
                        "size": [1, 1.12, 1],
                    }
                ],
            }
        return {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}],
        }

    return CreativeSession("接合模块", send, journal=log.__setitem__, budget=budget)


@pytest.mark.parametrize("approve", [True, False])
def test_remodel_remeasures_then_requires_blind_vote(approve: bool) -> None:
    """结构复测只能入围。保留退回的原稿、两版实拍和未通过美术终审的事实。"""
    log: dict[str, bytes] = {}
    task = _remodel_session(log, approve=approve)
    original, plan = _scene(), _design()
    original["objects"][1]["position"] = [0, 1.12, 0]
    snapshot = deepcopy(original)
    plan["identity"] = identity_report(plan, original)["members"]
    reviews: list[Record] = []
    final = remodel(task, _lens(), plan, original, reviews)
    audit = json.loads(log["rebuild-audit.json"])
    assert audit["before"]["issues"][0]["code"] == "gap"
    assert not audit["after"]["issues"]
    assert task.calls == 2 and not reviews[-1]["passed"]
    assert audit["changed"] == approve
    assert (final is not original) == approve
    assert original == snapshot
    assert identity_report(plan, final)["members"] == plan["identity"]
    assert len([p for p in log if p.endswith(".png")]) == 4


@pytest.mark.parametrize(("budget", "calls"), [(11, 0), (12, 1), (13, 2)])
def test_remodel_protects_budget_and_rejects_unrelated_edits(budget: int, calls: int) -> None:
    log: dict[str, bytes] = {}
    task = _remodel_session(log, invalid=True, budget=budget)
    original = _scene()
    assert remodel(task, _lens(), _design(), original, []) is original
    assert task.calls == calls
    assert not json.loads(log["rebuild-audit.json"])["changed"]
    assert "rebuild-proposal.png" not in log


def test_remodel_transport_failure_is_not_a_model_rejection() -> None:
    def no_network(_: Record) -> Record:
        raise ConnectionError("测试连接异常")

    with pytest.raises(ConnectionError):
        remodel(CreativeSession("模块装配", no_network), _lens(), _design(), _scene(), [])


@pytest.mark.parametrize(
    "damage", ["gap", "missing", "score", "member", "through", "contour", "new", "outside"]
)
def test_remodel_guards_individual_failures(damage: str) -> None:
    view = {"scores": {"a": 1.0, "b": 0.7}, "effective": 340.0, "score": 0.85}
    old: Record = {
        "front": deepcopy(view),
        "side": view,
        "issues": [{"code": "outside", "id": "f", "distance": 0.25, "blocking": True}],
        "joints": [{"child": "a", "parent": "b", "relative": 0.001}],
        "silhouette": {"confidence": 0.88, "error": 0.12},
    }
    new = deepcopy(old)
    assert safeguards(old, new) == []
    match damage:
        case "gap":
            new["joints"][0]["relative"] = 0.006
        case "missing":
            new["joints"] = []
        case "score":
            new["front"]["score"] = 0.5
        case "member":
            new["side"]["scores"]["a"] = 0.5
        case "through":
            new["side"]["effective"] = 180
        case "contour":
            new["silhouette"] = None
        case "new":
            new["issues"].append(
                {"code": "collapse", "id": "z", "blocking": True, "reason": "退化"}
            )
        case "outside":
            new["issues"][0]["distance"] = 0.3
    assert safeguards(old, new)
