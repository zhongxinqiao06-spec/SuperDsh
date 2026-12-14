"""离线主体验收。使用真实几何测量和软件光栅投影，审图服务由进程内受控回执替代。"""

import json
from base64 import b64decode
from copy import deepcopy

import pytest

from toolkits.studio_chat.craft_gate import adjudicate, inspect_subject
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.workspace import encode, sha


def _subject() -> tuple[Record, Record, Structure]:
    # 主视图前板完全挡住轴件，后上方应确认轴件。设计名与实物名特意不同。
    spec: Record = {
        "camera": {"eye": [0, 0, 10], "target": [0, 0, 0]},
        "width": 240,
        "height": 140,
        "materials": [{"id": "blue", "color": "#336699"}, {"id": "orange", "color": "#dd7733"}],
        "meshes": [{"id": "cube", "type": "box"}],
        "objects": [
            {
                "id": "frontPanel",
                "position": [0, 0, 0],
                "scale": [4, 2, 0.25],
                "mesh": "cube",
                "material": "blue",
            },
            {
                "id": "rearAxle",
                "position": [0, 0, -1.5],
                "scale": [1.5, 0.5, 0.5],
                "mesh": "cube",
                "material": "orange",
            },
        ],
    }
    plan: Record = {
        "members": [
            {"id": "panel", "tier": "core", "shape": "竖立薄板", "joint": "free"},
            {"id": "axle", "tier": "core", "shape": "板后横轴", "joint": "free"},
        ],
        "identity": [
            {"id": "panel", "status": "alias", "instances": ["frontPanel"]},
            {"id": "axle", "status": "alias", "instances": ["rearAxle"]},
        ],
        "joints": [],
    }
    profile = {"sections": [[0.1, 1], [0.5, 1], [0.9, 1]], "cavity": "none"}
    targets = Structure.model_validate(
        {
            "forms": [
                {
                    **profile,
                    "id": "panel",
                    "axis": [0, 0, 1],
                    "kind": "normal",
                    "size": [4, 2, 0.25],
                },
                {
                    **profile,
                    "id": "axle",
                    "axis": [1, 0, 0],
                    "kind": "long",
                    "size": [1.5, 0.5, 0.5],
                },
            ],
            "branches": [],
            "supports": [],
        }
    )
    return spec, plan, targets


def _vote(**changes: object) -> Record:
    return {
        "visible": {"panel": [0, 1], "axle": [2]},
        "observations": ["0号薄板正面完整，1号可见侧缘，2号可辨后置的横轴"],
        "defects": [],
        "passed": True,
        **changes,
    }


def _views() -> tuple[Record, list[Record]]:
    return (
        {"core": {"panel": ["left", "right"], "axle": ["shaft"]}, "issues": []},
        [{"visible": ["left"]}, {"visible": ["right"]}, {"visible": ["shaft"]}],
    )


def test_adjudication_matches_design_to_all_projected_instances() -> None:
    """一组可跨视图分辨。缺少任何一个重复实例都不能凭其余成员的投影通过。"""
    measured, views = _views()
    assert adjudicate(measured, views, _vote()) == []
    views[1]["visible"] = ["left"]
    reasons = adjudicate(measured, views, _vote())
    assert any("panel" in issue and "所有机位" in issue for issue in reasons)


def test_group_coverage_is_limited_to_views_confirmed_for_that_design() -> None:
    """2号机位确有右板，但模型只在该机位确认了轴件，不能拿轴件的机位替右板作证。"""
    measured, views = _views()
    views[1]["visible"] = ["left"]
    views[2]["visible"] = ["shaft", "right"]
    reasons = adjudicate(measured, views, _vote())
    assert any("panel" in r and "未被已确认的机位覆盖" in r for r in reasons)
    assert not adjudicate(measured, views, _vote(visible={"panel": [0, 2], "axle": [2]}))


@pytest.mark.parametrize(
    "failure",
    [
        "no_groups",
        "empty_group",
        "missing_view",
        "extra_view",
        "no_vote",
        "one_view",
        "contradiction",
        "not_seen",
    ],
)
def test_adjudication_rejects_incomplete_or_contradictory_evidence(failure: str) -> None:
    measured, views = _views()
    vote: Record | None = _vote()
    if failure == "no_groups":
        measured["core"] = {}
    elif failure == "empty_group":
        measured["core"]["axle"] = []
    elif failure == "missing_view":
        views.pop()
    elif failure == "extra_view":
        views.append({"visible": ["shaft"]})
    elif failure == "no_vote":
        vote = None
    elif failure == "one_view":
        views[0]["visible"] = ["left", "right", "shaft"]
        vote = _vote(visible={"panel": [0], "axle": [0]})
    elif failure == "contradiction":
        vote = _vote(visible={"panel": [0, 1], "axle": [0, 2]})
    else:
        vote = _vote(visible={"panel": [0, 1], "axle": []})
    assert adjudicate(measured, views, vote)


def test_neither_side_can_override_a_veto() -> None:
    measured, views = _views()
    assert adjudicate(measured, views, _vote(passed=False))
    measured["issues"] = ["轴心未接合"]
    assert adjudicate(measured, views, _vote()) == ["轴心未接合"]
    vote = _vote(passed=False, defects=["轴心未接合", "前板厚度异常"])
    assert adjudicate(measured, views, vote) == ["轴心未接合", "前板厚度异常"]


@pytest.mark.parametrize(
    "changes",
    [
        {"visible": {"panel": [0]}},
        {"visible": {"panel": [0], "axle": [2], "extra": [1]}},
        {"visible": {"panel": [0, 0], "axle": [2]}},
        {"visible": {"panel": [0], "axle": [3]}},
        {"visible": {"panel": [0], "axle": [-1]}},
        {"visible": {"panel": [True], "axle": [2]}},
        {"passed": "true"},
        {"observations": ["   "]},
        {"observations": []},
        {"observations": ["x" * 241]},
        {"defects": ["仍有阻塞问题"]},
        {"debug": "未经允许的键"},
    ],
)
def test_invalid_audit_does_not_reach_a_pass(changes: Record) -> None:
    measured, views = _views()
    with pytest.raises(ValueError):
        adjudicate(measured, views, _vote(**changes))


def _offline(
    log: dict[str, bytes], requests: list[Record], *answers: Record | str, budget: int = 3
) -> CreativeSession:
    """只按测试给定顺序响应。多余调用立即失败，禁止隐式调用真实配置。"""
    replies = iter(answers)

    def send(payload: Record) -> Record:
        requests.append(payload)
        answer = next(replies, None)
        if answer is None:
            raise AssertionError("不应再请求审图")
        raw = answer if isinstance(answer, str) else json.dumps(answer)
        return {
            "model": "deepseek-flash",
            "choices": [{"message": {"content": raw}, "finish_reason": "stop"}],
        }

    return CreativeSession("检查立板和横轴", send, journal=log.__setitem__, budget=budget)


def test_inspection_archives_real_views_and_only_sends_independent_evidence() -> None:
    """归档哈希应可由原始内容复算。独立复审只接收设计意图与实拍，不泄露几何裁决。"""
    spec, plan, targets = _subject()
    frozen = deepcopy((spec, plan, targets))
    log: dict[str, bytes] = {}
    requests: list[Record] = []
    task = _offline(log, requests, _vote())
    decision, pictures = inspect_subject(task, spec, plan, targets)
    assert (spec, plan, targets) == frozen
    assert decision["passed"] and not decision["issues"]
    assert decision["model"] == _vote()
    assert task.calls == len(requests) == 1
    assert decision == json.loads(log["verdict.json"])
    assert decision["scene"] == sha(encode(spec))
    assert decision["geometry"] == sha(log["measured.json"])
    assert decision["projections"] == sha(log["projections.json"])
    measured = json.loads(log["measured.json"])
    views = json.loads(log["projections.json"])
    assert measured["core"] == {"panel": ["frontPanel"], "axle": ["rearAxle"]}
    assert decision["measurements"] == [
        {"key": key, "actualOverTarget": [1, 1, 1], "sections": [1, 1, 1]}
        for key in ("frontPanel", "rearAxle")
    ]
    assert "rearAxle" not in views[0]["visible"] and "rearAxle" in views[2]["visible"]
    assert len(pictures) == len(views) == len(set(decision["pictures"])) == 3
    receipt = json.loads(log["core-review-1.json"])
    assert receipt["requestSHA256"] == sha(encode(requests[0]))
    content = requests[0]["messages"][1]["content"]
    message = json.loads(content[0]["text"])
    assert message["核心ID及设计意图"] == {"panel": "竖立薄板", "axle": "板后横轴"}
    assert not ({"issues", "measurements", "geometry", "identity", "projections"} & message.keys())
    assert "rearAxle" not in content[0]["text"]
    assert len(content) == 7
    for index, (label, pixels) in enumerate(pictures):
        row = views[index]
        assert pixels.startswith(b"\x89PNG\r\n\x1a\n")
        assert log[f"view-{index}.png"] == pixels
        assert content[2 * index + 1]["text"] == label == row["label"]
        assert b64decode(content[2 * index + 2]["image_url"]["url"].split(",", 1)[1]) == pixels
        assert (
            receipt["inputs"][label]
            == sha(pixels)
            == row["imageSHA256"]
            == decision["pictures"][index]
        )
        assert row["sceneSHA256"] == sha(encode({**spec, **row["overrides"]}))


@pytest.mark.parametrize("failure", ["blocked", "projection", "geometry", "empty_binding"])
def test_valid_vote_does_not_bypass_inspection_or_trigger_a_revote(failure: str) -> None:
    spec, plan, targets = _subject()
    vote = _vote()
    if failure == "blocked":
        vote = _vote(passed=False, defects=["2号轴件未接合"])
    elif failure == "projection":
        vote = _vote(visible={"panel": [0, 1], "axle": [0, 2]})
    elif failure == "geometry":
        spec["objects"][1]["scale"] = [1.5, 0.5, 0.12]
    else:
        plan["identity"].pop()
    log: dict[str, bytes] = {}
    task = _offline(log, [], vote)
    decision, pictures = inspect_subject(task, spec, plan, targets)
    assert task.calls == 1 and not decision["passed"] and len(pictures) == 3
    assert decision["model"] == vote
    assert "core-review-1-invalid.json" not in log
    if failure == "projection":
        assert any("axle" in msg and "矛盾" in msg for msg in decision["issues"])
    if failure == "geometry":
        assert json.loads(log["measured.json"])["issues"]
    if failure == "empty_binding":
        assert json.loads(log["measured.json"])["core"]["axle"] == []
    if failure == "blocked":
        assert decision["issues"] == vote["defects"]


@pytest.mark.parametrize(
    ("budget", "corrected", "expected_calls"),
    [(1, False, 1), (2, True, 2), (3, False, 2), (0, False, 0)],
)
def test_invalid_response_retries_only_once_with_same_pictures(
    budget: int, corrected: bool, expected_calls: int
) -> None:
    log: dict[str, bytes] = {}
    requests: list[Record] = []
    task = _offline(
        log,
        requests,
        '{"visible":',
        _vote() if corrected else _vote(passed="yes"),
        budget=max(1, budget),
    )
    if budget == 0:
        task.calls = task.budget
    decision, pictures = inspect_subject(task, *_subject())
    assert len(requests) == expected_calls
    assert decision["passed"] is corrected
    assert decision["model"] == (_vote() if corrected else None)
    assert len(pictures) == 3 and json.loads(log["verdict.json"]) == decision
    if expected_calls:
        assert "core-review-1-invalid.json" in log
    if expected_calls == 2:
        original, resubmitted = [req["messages"][1]["content"] for req in requests]
        assert original[1:] == resubmitted[1:]
        assert ("core-review-2-invalid.json" in log) != corrected


@pytest.mark.parametrize("error", ["empty_plan", "camera"])
def test_preflight_rejection_retains_scene_hash_without_evidence_fabrication(error: str) -> None:
    spec, plan, targets = _subject()
    if error == "empty_plan":
        plan["members"] = []
    else:
        spec["camera"]["eye"] = spec["camera"]["target"]
    log: dict[str, bytes] = {}
    task = _offline(log, [])
    decision, pictures = inspect_subject(task, spec, plan, targets)
    assert not pictures and task.calls == 0 and decision["model"] is None
    assert not decision["passed"] and decision["scene"] == sha(encode(spec))
    assert decision["issues"] and json.loads(log["verdict.json"]) == decision
    assert not any(key.endswith(".png") for key in log)


def test_transport_failure_retains_existing_evidence_without_forging_a_vote() -> None:
    log: dict[str, bytes] = {}

    def fail(_: Record) -> Record:
        raise ConnectionError("模拟服务不可用")

    task = CreativeSession("检查两件", fail, journal=log.__setitem__)
    with pytest.raises(ConnectionError):
        inspect_subject(task, *_subject())
    assert task.calls == 1 and "verdict.json" not in log
    assert {
        "view-0.png",
        "view-1.png",
        "view-2.png",
        "projections.json",
        "measured.json",
    } <= log.keys()
