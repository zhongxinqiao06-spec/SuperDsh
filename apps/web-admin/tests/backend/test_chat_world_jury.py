"""真实首帧投影与离线评审票据。检查几何和图片是否同时换序，禁止出网。"""

import json
from base64 import b64decode
from copy import deepcopy
from dataclasses import replace

import pytest

from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.graphics import proof_sheet
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.workspace import encode, sha
from toolkits.studio_chat.world_camera import Motion, attach_motion, inspect_world
from toolkits.studio_chat.world_direction import Stage, stage
from toolkits.studio_chat.world_evidence import compare_subject
from toolkits.studio_chat.world_jury import Exhibit, examine, judge
from toolkits.studio_chat.world_observe import Intent, Plate
from toolkits.studio_chat.world_plan import WorldPlan

_INTENT = Intent(
    action="rebuild",
    diagnosis="展品太高",
    structure="压低展品上缘",
    appearance="磨砂表面",
    criteria=["主体横向舒展"],
)
type Pair = tuple[Exhibit, Exhibit]


class _Jury:
    """使用真实会话包装和账本，固定票据只从内存传递。"""

    def __init__(self, *choices: str, budget: int = 10) -> None:
        self.choices = list(choices)
        self.logs: dict[str, bytes] = {}
        self.requests: list[tuple[Record, dict[str, bytes]]] = []
        self.task = CreativeSession(
            "观察展台", self.reply, journal=self.logs.__setitem__, budget=budget
        )

    def reply(self, request: Record) -> Record:
        assert self.choices, "不应追加评审"
        content = request["messages"][-1]["content"]
        context = json.loads(content[0]["text"])
        images = {
            item["text"]: b64decode(data["image_url"]["url"].partition(",")[2], validate=True)
            for item, data in zip(content[1::2], content[2::2], strict=True)
        }
        self.requests.append((context, images))
        vote = {"choice": self.choices.pop(0), "reason": f"本票私有意见{len(self.requests)}"}
        return {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"content": encode(vote).decode()}}],
        }


def _shoot(scene: Stage) -> Plate:
    views = [
        render_scene({**scene.spec, "width": 144, "height": 84, "samples": 1, "camera": cam})
        for cam in scene.cameras()
    ]
    return Plate(views[0], proof_sheet(views).png, views)


@pytest.fixture(scope="module")
def pair() -> Pair:
    plan = WorldPlan.model_validate(
        {
            "title": "展架",
            "concept": "展台与平地",
            "action": "静止",
            "background": "#111122",
            "ambient": 0.4,
            "horizon": "#8899bb",
            "light": {"direction": [1, 2, 1]},
            "effects": {},
            "cameras": [{"eye": [x, 3, 10], "target": [0, 1, 0]} for x in (0, 4, -4, 1)],
            "slots": [
                {
                    "id": "actor",
                    "design": "展品",
                    "detail": True,
                    "base": [0, 0, 0],
                    "size": [2, 2, 2],
                    "color": "#df8936",
                },
                {
                    "id": "ground",
                    "design": "地面",
                    "base": [0, -1, 0],
                    "size": [30, 1, 30],
                    "color": "#788899",
                },
            ],
        }
    )
    base = stage(plan, [], Motion(type="static"))
    trial = deepcopy(base)
    trial.spec["objects"][0]["scale"] = [3.2, 1, 1]
    trial.evidence = inspect_world(trial.spec, trial.ids, trial.shots)
    recorder = _Jury()
    first = examine(recorder.task, base, _shoot(base), "first")
    updated = examine(recorder.task, trial, _shoot(trial), "updated")
    for key, exhibit in [("first", first), ("updated", updated)]:
        saved = json.loads(recorder.logs[key + "-evidence.json"])
        assert saved == {"spec": sha(encode(exhibit.scene.spec)), **exhibit.evidence}
        assert len(saved["views"]) == 3 and saved["parts"][0]["id"] in exhibit.scene.ids
    assert first.evidence["summary"] != updated.evidence["summary"]
    assert recorder.task.calls == 0
    return first, updated


def _verify_order(jury: _Jury, left: Exhibit, right: Exhibit, index: int) -> None:
    context, images = jury.requests[index]
    assert context["A实测"] == left.evidence["summary"]
    assert context["B实测"] == right.evidence["summary"]
    assert context["从A到B"] == compare_subject(left.evidence, right.evidence)["summary"]
    assert context["核验项目"] == _INTENT.criteria
    text = encode(context).decode()
    assert "本票私有意见" not in text and left.digest not in text and right.digest not in text
    assert '"mask"' not in text
    expected = {"A": left.plate.board, "B": right.plate.board}
    if index == 2:
        expected.update({"A主视": left.plate.front, "B主视": right.plate.front})
        assert "复核方法" in context
    assert images == expected


def test_reverse_order_moves_images_geometry_and_deltas_together(pair: Pair) -> None:
    jury = _Jury("B", "A")
    a, b = pair
    chosen, outcome = judge(jury.task, a, b, _INTENT, name="select", scope="actor")
    assert chosen is b and outcome["adopted"] and jury.task.calls == 2
    _verify_order(jury, a, b, 0)
    _verify_order(jury, b, a, 1)
    assert [v["order"] for v in outcome["votes"]] == [[a.digest, b.digest], [b.digest, a.digest]]
    assert 0 < outcome["change"]["任一通道变化超过8的画幅比例"] < 1
    assert json.loads(jury.logs["select-decision.json"]) == outcome


@pytest.mark.parametrize(
    "votes", [("B", "B"), ("A", "A"), ("tie", "tie"), ("tie", "B"), ("invalid",)]
)
def test_opposition_tie_or_invalid_vote_cannot_be_outvoted(
    pair: Pair, votes: tuple[str, ...]
) -> None:
    jury = _Jury(*votes)
    chosen, outcome = judge(jury.task, *pair, _INTENT, name="retain", scope="actor")
    assert chosen is pair[0] and not outcome["adopted"]
    assert jury.task.calls == len(votes)


@pytest.mark.parametrize("accept", [True, False])
def test_single_win_and_tie_request_one_large_view_recheck(pair: Pair, accept: bool) -> None:
    a, b = pair
    left, right = (b, a) if a.digest < b.digest else (a, b)
    third = "A" if (left is b) == accept else "B"
    jury = _Jury("tie", "A", third, budget=6)
    jury.task.calls = 1
    chosen, result = judge(jury.task, a, b, _INTENT, name="final", scope="actor", reserve=2)
    assert jury.task.calls == 4 and len(result["votes"]) == 3
    assert result["adopted"] is accept and chosen is (b if accept else a)
    _verify_order(jury, left, right, 2)


@pytest.mark.parametrize(("budget", "count"), [(4, 0), (5, 2)])
def test_reserve_limits_both_initial_ballot_and_third_vote(
    pair: Pair, budget: int, count: int
) -> None:
    jury = _Jury("B", "tie", budget=budget)
    jury.task.calls = 1
    chosen, result = judge(jury.task, *pair, _INTENT, name="cost", scope="actor", reserve=2)
    assert jury.task.calls == 1 + count and len(result["votes"]) == count
    assert not result["adopted"] and chosen is pair[0]


@pytest.mark.parametrize("fault", ["identity", "camera", "time", "blocked", "duplicate"])
def test_hard_rejection_before_first_vote(pair: Pair, fault: str) -> None:
    a, b = pair
    scene = deepcopy(b.scene)
    if fault == "identity":
        scene.ids.append("missing")
    elif fault == "camera":
        scene.spec["camera"]["fov"] += 5
    elif fault == "time":
        scene.spec["time"] = 0.5
    elif fault == "blocked":
        scene.evidence["metrics"]["blockedViews"] += 1
    jury = _Jury()
    second = examine(jury.task, scene, a.plate if fault == "duplicate" else b.plate, "trial")
    chosen, result = judge(jury.task, a, second, _INTENT, name="locked", scope="actor")
    assert chosen is a and not result["adopted"] and jury.task.calls == 0
    assert not result["votes"] and "locked-decision.json" in jury.logs


def test_environment_jury_only_accepts_unchanged_subject(pair: Pair) -> None:
    a, b = pair
    jury = _Jury()
    chosen, result = judge(jury.task, a, b, _INTENT, name="set", scope="set")
    assert chosen is a and not result["adopted"] and not jury.requests
    scene = deepcopy(a.scene)
    scene.spec["background"] = "#eeddaa"
    scene.spec["horizon"] = "#ddbb88"
    jury = _Jury("B", "A")
    decorated = examine(jury.task, scene, _shoot(scene), "decorated")
    chosen, result = judge(jury.task, a, decorated, _INTENT, name="set", scope="set")
    assert chosen is decorated and result["adopted"]
    assert all(context["核验项目"] != _INTENT.criteria for context, _ in jury.requests)


@pytest.mark.parametrize("change", ["shape", "mesh", "material", "motion", "subpixel"])
def test_set_cannot_hide_actor_edits_behind_an_unchanged_outline(pair: Pair, change: str) -> None:
    """内件被外壳挡满，换网格或改尺寸都不会改变任何机位的外轮廓。"""
    scene = deepcopy(pair[0].scene)
    if change == "subpixel":
        scene.spec["objects"][0]["scale"] = [0.001, 0.001, 0.001]
    else:
        scene.spec["meshes"].append({"id": "actor.inner", "type": "box"})
        scene.spec["objects"].append(
            {
                **scene.spec["objects"][0],
                "id": "actor.inside",
                "mesh": "actor.inner",
                "scale": [0.5, 0.5, 0.5],
            }
        )
        scene.ids.append("actor.inside")
    jury = _Jury()
    a = examine(jury.task, scene, _shoot(scene), "initial")
    trial = deepcopy(scene)
    trial.spec["horizon"] = "#ffd899"
    if change == "shape":
        trial.spec["objects"][-1]["scale"] = [0.2, 0.5, 0.5]
    elif change == "mesh":
        trial.spec["meshes"][-1] = {"id": "actor.inner", "type": "cylinder", "segments": 10}
    elif change == "material":
        key = trial.spec["objects"][0]["material"]
        next(m for m in trial.spec["materials"] if m["id"] == key)["color"] = "#403020"
    elif change == "motion":
        trial.spec = attach_motion(trial.spec, trial.ids, {"type": "rigid", "travel": [1, 0, 0]})
    b = examine(jury.task, trial, _shoot(trial), "update")
    assert a.plate.board != b.plate.board
    diff = compare_subject(a.evidence, b.evidence)
    assert all(v["iou"] == (None if change == "subpixel" else 1) for v in diff["views"])
    chosen, result = judge(jury.task, a, b, _INTENT, name="background", scope="set")
    assert chosen is a and not result["adopted"] and jury.task.calls == 0


@pytest.mark.parametrize(
    "change",
    ["spec", "identity", "shots", "evidence", "inspection", "front", "board", "view", "seal"],
)
def test_stale_exhibit_rejected_before_vote(pair: Pair, change: str) -> None:
    a, b = deepcopy(pair)
    if change == "spec":
        a.scene.spec["ambient"] = 0.9
    elif change == "identity":
        b.scene.ids.clear()
    elif change == "shots":
        a.scene.shots.views[0].camera.eye[0] += 1
    elif change == "evidence":
        b.evidence["summary"].clear()
    elif change == "inspection":
        a.scene.evidence["issues"].append("后补意见")
    elif change == "front":
        b = replace(b, plate=replace(b.plate, front=a.plate.front))
    elif change == "board":
        b = replace(b, plate=replace(b.plate, board=a.plate.board))
    elif change == "view":
        b.plate.views.pop()
    else:
        b = replace(b, seal=a.seal)
    jury = _Jury()
    with pytest.raises(ValueError, match="失效"):
        judge(jury.task, a, b, _INTENT, name="stale", scope="actor")
    assert not jury.requests and not jury.logs
