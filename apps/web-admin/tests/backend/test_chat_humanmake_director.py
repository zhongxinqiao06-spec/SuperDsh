"""人物与通用主体分流，包含真实网格编译和图片复核。仅模型收发使用固定答复。"""

import json
import re
from copy import deepcopy

import pytest

from toolkits.studio_chat.craft_budget import inventory
from toolkits.studio_chat.craft_design import Lens, direct_world
from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_semantics import semantic_report
from toolkits.studio_chat.craft_subject import SubjectRejected, build_subject
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.humanmake import HumanDesign, _data, actor
from toolkits.studio_chat.humanmake_director import _Intent, _stride_candidate
from toolkits.studio_chat.humanmake_lift import check_lift, probe_lift
from toolkits.studio_chat.workspace import sha


def _lens() -> Record:
    return dict(
        title="演员",
        concept="自然光",
        rect=[390, 55, 810, 648],
        silhouette="成年雕塑",
        form="assembly",
        builder="humanmake",
        motion="rigid",
        horizonY=320,
        groundY=650,
        fov=45,
        sky="#aabbcc",
        horizon="#ffddbb",
        fog="#aaccee",
        extinction=0,
        ambient=0.5,
        sun=dict(direction=[1, 1, 1]),
        bloom=0,
        ground="solid",
        floorColor="#848486",
        wave=0,
        reflection=0,
    )


def _run(budget: int, *answers: Record) -> tuple[CreativeSession, dict[str, bytes]]:
    outputs: dict[str, bytes] = {}
    stream = iter(answers)

    def send(req: Record) -> Record:
        body = req["messages"][-1]["content"]
        if isinstance(body, list):
            assert len([m for m in body if m["type"] == "image_url"]) == 4
        return dict(
            model="deepseek-flash",
            choices=[dict(finish_reason="stop", message=dict(content=json.dumps(next(stream))))],
        )

    return CreativeSession("雕塑", send, journal=outputs.__setitem__, budget=budget), outputs


def _intent() -> Record:
    return dict(contacts={}, bend=False, raised=1, stride=False)


def test_missing_route_preserves_general_subject_protocol() -> None:
    raw = _lens()
    del raw["builder"]
    lens = Lens.model_validate(raw)
    assert lens.builder == "general" and "builder" not in lens.model_dump()
    assert Lens.model_validate(lens.model_dump()) == lens


def test_human_uses_exact_pose_before_review_and_retains_identity() -> None:
    part = dict(pose=dict(left=dict(raiseSide=135)))
    task, files = _run(5, _lens(), _intent(), {}, part, dict(passed=True, issues=[]))
    main = build_subject(task, direct_world(task))
    main.verify()
    assert task.calls == 5
    assert "human-design-1-1-invalid.json" in files
    assert "subject-contract.json" not in files
    assert main.decision["builder"] == "humanmake"
    assert not main.decision["published"] and not main.decision["artApproved"]
    proof = main.decision["attempts"][0]
    assert proof["pictures"] == [sha(files[f"subject-1-view-{i}.png"]) for i in range(3)]
    assert proof["framed"] == sha(files["subject-1-framed.png"])
    assert "inspection_floor" not in {m["id"] for m in main.spec["objects"]}
    assert inventory(main.plan, main.spec)["total"] == proof["measurements"]["faces"]
    assert not semantic_report(main.plan, main.spec)["blockers"]
    assert all(item["instances"] for item in identity_report(main.plan, main.spec)["members"])
    main.spec["objects"][0]["position"][0] += 0.5
    with pytest.raises(ValueError, match="验收"):
        main.verify()


def test_rejection_cannot_be_published_or_repeated() -> None:
    raw = dict(pose=dict(right=dict(raiseSide=145)))
    task, files = _run(5, _intent(), raw, dict(passed=False, issues=["手掌方向"]), raw)
    with pytest.raises(SubjectRejected) as err:
        build_subject(task, Lens.model_validate(_lens()))
    assert not err.value.receipt["environmentStarted"]
    assert "subject-1-view-0.png" in files
    assert "subject-2-view-0.png" not in files
    assert "subject-1-scene.json" not in files


@pytest.mark.parametrize(
    "changes",
    [
        dict(raised=0, raisedHands=["hand.R"]),
        dict(raised=2, raisedHands=["hand.R", "hand.R"]),
        dict(raised=1, raisedHands=["right"]),
        dict(slightBend=True),
    ],
)
def test_hand_intent_rejects_ambiguous_or_inconsistent_axes(changes: Record) -> None:
    with pytest.raises(ValueError):
        _Intent.model_validate({**_intent(), **changes})


def test_combined_motion_rejects_wrong_hand_before_rendering() -> None:
    """背视不能镜像解剖左右。通过的侧别、前倾和步幅必须共同出现在成模证据中。"""
    intent = dict(_intent(), raisedHands=["hand.R"], bend=True, slightBend=True, stride=True)
    left = dict(hip=12, raiseSide=135)
    right = dict(hip=-10, raiseSide=20)
    wrong: Record = dict(goal="gesture", view="back", pose=dict(bend=12, left=left, right=right))
    corrected = deepcopy(wrong)
    corrected["pose"]["left"]["raiseSide"] = 20
    corrected["pose"]["right"]["raiseSide"] = 135
    task, files = _run(4, intent, wrong, corrected, dict(passed=True, issues=[]))
    hero = build_subject(task, Lens.model_validate(_lens()))
    hero.verify()
    assert task.calls == 4
    rejection = json.loads(files["human-design-1-1-invalid.json"])
    assert "pose.right" in rejection["reason"] and rejection["candidate"] == wrong
    accepted = json.loads(files["subject-1-human.json"])
    assert accepted["intent"]["raisedHands"] == ["hand.R"]
    assert accepted["input"] == corrected
    proof = hero.decision["attempts"][0]["measurements"]
    assert proof["wristRise"]["R"] > 0 > proof["wristRise"]["L"]
    assert proof["bendDeg"] == 12 and abs(proof["strideCm"]) > 10


@pytest.mark.parametrize(("side", "key"), [("L", "left"), ("R", "right")])
def test_lift_single_axis_advice_replays_on_full_mesh(side: str, key: str) -> None:
    source = HumanDesign.model_validate(dict(pose=dict(bend=15, turn=12)))
    frozen = source.model_copy(deep=True)
    with pytest.raises(ValueError) as invalid:
        probe_lift(_data(), source, 1, [side], set())
    hint = re.search(rf"pose\.{key}\.(\w+)=(-?[0-9.]+) 可达 \+([0-9.]+)", str(invalid.value))
    assert hint and source == frozen
    corrected = source.model_dump()
    corrected["pose"][key][hint[1]] = float(hint[2])
    _, proof = actor(HumanDesign.model_validate(corrected))
    assert proof["wristRise"][side] == pytest.approx(float(hint[3]), abs=0.01)
    check_lift(proof["wristRise"], 1, [side])
    with pytest.raises(ValueError, match="接触目标"):
        probe_lift(_data(), source, 1, [side], {"hand." + side})


def test_unbound_hand_and_two_hand_requirements_stay_distinct() -> None:
    old = _Intent.model_validate(_intent())
    assert old.raisedHands == [] and "raisedHands" not in old.model_dump()
    rise = {"L": 0.0, "R": 1.0}
    check_lift(rise, 1, [])
    with pytest.raises(ValueError, match="pose.left"):
        check_lift(rise, 1, ["L"])
    with pytest.raises(ValueError):
        check_lift(rise, 2, [])
    check_lift({"L": 10.0, "R": 1.0}, 2, ["L", "R"])


def test_small_budget_does_not_spend_a_model_call() -> None:
    task, files = _run(2)
    with pytest.raises(SubjectRejected):
        build_subject(task, Lens.model_validate(_lens()))
    assert task.calls == 0 and list(files) == ["subject-decision.json"]


@pytest.mark.parametrize("goal", ["stride", "gesture", "bend"])
def test_motion_goal_must_be_measured(goal: str) -> None:
    raw = HumanDesign.model_validate(dict(goal=goal))
    frozen = deepcopy(raw)
    with pytest.raises(ValueError):
        actor(raw)
    assert raw == frozen


def test_stride_phase_retains_leg_geometry_and_requires_a_new_review() -> None:
    proposal = HumanDesign.model_validate(
        dict(
            goal="stride",
            pose=dict(left=dict(hip=24, forward=28), right=dict(hip=-15, forward=-19)),
        )
    )
    original = deepcopy(proposal)
    _, initial = actor(proposal)
    assert initial["armSwingCm"] * initial["strideCm"] > 0
    design, _, after = _stride_candidate(proposal, initial)
    assert proposal == original and design != original
    assert after["armSwingCm"] * after["strideCm"] < 0
    for k in ("ankle.L", "ankle.R", "knee.L", "knee.R"):
        assert after["joints"][k] == initial["joints"][k]
    task, files = _run(
        3,
        dict(_intent(), raised=0, stride=True),
        proposal.model_dump(),
        dict(passed=False, issues=["姿态需重做"]),
    )
    with pytest.raises(SubjectRejected):
        build_subject(task, Lens.model_validate(_lens()))
    receipt = json.loads(files["subject-1-human.json"])
    assert receipt["measurements"]["armAdjustment"]["afterCm"] < 0
    assert "subject-1-scene.json" not in files


def test_small_stance_gap_is_closed_on_the_final_shoe_vertices() -> None:
    design = HumanDesign.model_validate(dict(goal="stand", pose=dict(left=dict(spread=7))))
    spec, e = actor(design)
    assert 0 < e["groundAdjustmentCm"] < 1.4
    assert e["soleGapCm"] == {"L": 0, "R": 0}
    bottoms = [v for m in spec["meshes"] if m["id"].startswith("hm_sole_") for v in m["vertices"]]
    for s in (1, -1):
        assert min(v[1] for v in bottoms if s * v[0] > 0) == 0
