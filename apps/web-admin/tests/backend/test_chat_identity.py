"""只使用合成零件和虚拟回执验证身份继承、连接范围与逐支路回退。"""

import json
from copy import deepcopy

import pytest

from toolkits.studio_chat import craft_join
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_identity import identity_report, resolve_plan
from toolkits.studio_chat.craft_inspection import guard_form, inspect_form
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import joint_gaps


def _scene() -> Record:
    return {
        "width": 240,
        "height": 140,
        "camera": {"eye": [0, 0, 10], "target": [0, 0, 0]},
        "materials": [{"id": "paint", "color": "#77aacc"}],
        "meshes": [{"id": "cube", "type": "box"}],
        "objects": [
            {"id": key, "mesh": "cube", "position": [x, 0, 0], "material": "paint"}
            for key, x in [("root", 0), ("west", -1.12), ("east", 1.12)]
        ],
    }


def _plan(*children: str) -> Record:
    return {
        "members": [
            {"id": "root", "parent": None, "joint": "free", "show": True},
            *[{"id": key, "parent": "root", "joint": "touch", "show": True} for key in children],
        ]
    }


def _session(log: dict[str, bytes], result: object, budget: int = 24) -> CreativeSession:
    def answer(request: Record) -> Record:
        assert "身份核查" in request["messages"][0]["content"]
        body = {"content": json.dumps(result)}
        return {"model": "deepseek-flash", "choices": [{"finish_reason": "stop", "message": body}]}

    return CreativeSession("合成支架", answer, journal=log.__setitem__, budget=budget)


def test_identity_freezes_members_preserves_semantics_and_tracks_removal() -> None:
    scene = _scene()
    plan = _plan("west", "right", "back", "missing")
    saved = deepcopy(plan)
    log: dict[str, bytes] = {}
    task = _session(log, {"bindings": {"right": ["east"]}, "merged": {"back": "root"}})
    tracked = resolve_plan(task, plan, scene)
    result = json.loads(log["identity.json"])
    assert plan == saved and tracked["members"] == saved["members"] and task.calls == 1
    assert result["counts"] == {"planned": 4, "direct": 1, "resolved": 1, "unverified": 2}
    assert result["pairs"] == [["west", "root"], ["east", "root"]]
    assert result["members"][3] == {
        "id": "back",
        "status": "merged",
        "instances": [],
        "containedIn": "root",
    }
    before = inspect_form(scene, tracked, None, [])
    assert before["absent"] == ["back", "missing"]
    scene["objects"].pop()
    later = identity_report(tracked, scene)
    assert later["members"][2]["status"] == "removed"
    assert later["counts"]["unverified"] == 3
    assert guard_form(before, inspect_form(scene, tracked, None, []))


def test_split_inherits_each_parent_but_does_not_guess_child_order() -> None:
    plan = _plan("both", "accessory")
    plan["members"][-1]["parent"] = "both"
    scene = _scene()
    scene["objects"].append({**scene["objects"][0], "id": "accessory"})
    tracked = resolve_plan(_session({}, {"bindings": {"both": ["west", "east"]}}), plan, scene)
    report = identity_report(tracked, scene)
    assert report["counts"]["resolved"] == 1 and report["counts"]["unverified"] == 1
    assert report["pairs"] == [["west", "root"], ["east", "root"]]
    assert report["links"][1]["reason"]
    scene["objects"].pop(1)
    assert not identity_report(tracked, scene)["pairs"]


@pytest.mark.parametrize(
    "proposal",
    [
        {"bindings": {"a": ["west"], "b": ["west"]}},
        {"bindings": {"a": ["root"], "b": ["unknown"]}},
        {"bindings": {"a": ["west", "west"], "b": ["east", "missing"]}},
        {"bindings": {"a": [["west"]], "b": "east"}},
        {"bindings": {"a": ["east"]}, "merged": {"a": "root"}},
        {"bindings": []},
        [],
    ],
)
def test_conflicting_ownership_never_moves_an_unrelated_part(proposal: object) -> None:
    scene = _scene()
    task = _session({}, proposal)
    tracked = resolve_plan(task, _plan("a", "b"), scene)
    report = identity_report(tracked, scene)
    assert not report["pairs"] and report["counts"]["unverified"] == 2
    assert task.calls == 1


def test_low_budget_preserves_exact_and_never_guesses_with_substrings() -> None:
    scene = _scene()
    task = _session({}, {}, budget=15)
    tracked = resolve_plan(task, _plan("east", "west_suffix"), scene)
    assert not task.calls
    assert identity_report(tracked, scene)["pairs"] == [["east", "root"]]


@pytest.mark.parametrize("count", [2, 33])
def test_linear_repeats_are_verified_as_a_whole_or_counted_unverified(count: int) -> None:
    scene = _scene()
    scene["arrays"] = [{**scene["objects"].pop(), "count": count, "step": [0, 1, 0]}]
    task = _session({}, {})
    tracked = resolve_plan(task, _plan("east"), scene)
    report = identity_report(tracked, scene)
    assert not task.calls and report["members"][1]["status"] == "array"
    if count <= 32:
        assert report["pairs"] == [[f"east.0.{i}", "root"] for i in range(count)]
    else:
        assert not report["pairs"] and report["counts"]["unverified"] == 1


def test_radial_alias_claims_specific_sibling_without_double_count() -> None:
    scene = _scene()
    scene["objects"][-1]["id"] = "west.radial.1"
    plan = _plan("west", "opposite")
    task = _session({}, {"bindings": {"opposite": ["west.radial.1"]}})
    report = identity_report(resolve_plan(task, plan, scene), scene)
    assert report["pairs"] == [["west", "root"], ["west.radial.1", "root"]]
    assert report["counts"]["unverified"] == 0


def test_disputed_aliases_never_erase_radial_members_from_owner() -> None:
    scene = _scene()
    scene["objects"][-1]["id"] = "west.radial.1"
    plan = _plan("west", "opposite", "other")
    request = {"bindings": {"opposite": ["west.radial.1"], "other": ["west.radial.1"]}}
    tracked = resolve_plan(_session({}, request), plan, scene)
    report = identity_report(tracked, scene)
    assert report["members"][1]["instances"] == ["west", "west.radial.1"]
    assert report["counts"]["unverified"] == 2


def test_automatic_replay_keeps_independent_repair_after_batch_veto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = _scene()
    saved = deepcopy(scene)
    log: dict[str, bytes] = {}
    task = _session(log, {})
    plan = resolve_plan(task, _plan("west", "east"), scene)

    def blocked(_: Record, measured: Record) -> list[str]:
        return ["关键件被遮挡"] if measured["joints"][0]["relative"] < 0.005 else []

    monkeypatch.setattr(craft_join, "guard_form", blocked)
    lens = Lens.model_validate(
        {
            "title": "连接模拟",
            "concept": "铰链",
            "silhouette": "双臂",
            "form": "assembly",
            "motion": "rigid",
            "rect": [120, 100, 940, 600],
            "horizonY": 330,
            "groundY": 650,
            "fov": 45,
            "sky": "#44558A",
            "horizon": "#999999",
            "fog": "#BBBBBB",
            "extinction": 0,
            "ambient": 0.3,
            "sun": {"direction": [1, 1, 1]},
            "bloom": 0,
            "ground": "solid",
            "floorColor": "#AAAAAA",
            "wave": 0,
            "reflection": 0,
        }
    )
    solved = craft_join.settle(task, lens, plan, scene)
    gaps = joint_gaps(solved, [("west", "root"), ("east", "root")])
    assert not task.calls and scene == saved and gaps[0] > 0.1 and gaps[1] < 1e-5
    attempts = json.loads(log["fit-decision.json"])["attempts"]
    assert len(attempts) == 2 and attempts[0]["blockers"] and attempts[1]["partial"]
    assert not attempts[1]["blockers"]
