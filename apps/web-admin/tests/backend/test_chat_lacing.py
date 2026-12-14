"""离线双轨线束验证。所有样本由无外部资源的合成零件建立。"""

import json
from copy import deepcopy

import pytest

from toolkits.studio_chat.craft_lacing import Bundle, fit_bundle, lace
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import prepare_rest


def _frame() -> Record:
    return {
        "width": 360,
        "height": 210,
        "camera": {"eye": [0, 0, 11], "target": [0, 0, 0], "fov": 50},
        "materials": [{"id": "lacquer", "color": "#576644"}, {"id": "steel", "color": "#c0afa1"}],
        "meshes": [{"id": "wood", "type": "box"}, {"id": "pin", "type": "cylinder", "segments": 8}],
        "objects": [
            {
                "id": name,
                "position": [0, y, 0],
                "rotation": [0, 0, angle],
                "scale": [5, 0.3, 0.35],
                "material": "lacquer",
                "mesh": "wood",
            }
            for name, y, angle in [("frame1", 2, 0), ("frame2", -1, -12)]
        ],
    }


def _group() -> Bundle:
    return Bundle(rails=["frame1", "frame2"], existing=[], material="steel", count=9, spread="x")


@pytest.mark.parametrize("style", ["wire", "rod"])
@pytest.mark.parametrize("spread", ["x", "fan"])
def test_complete_assembly_without_duplicates_or_material_changes(style: str, spread: str) -> None:
    original = _frame()
    saved = deepcopy(original)
    pattern = _group().model_copy(update={"style": style, "spread": spread})
    spec, log = fit_bundle(original, pattern)
    assert original == saved and log["changed"]
    assert len(spec["objects"]) == 11 and spec["meshes"] == saved["meshes"]
    assert log["visible"] == 9
    assert max(max(row) for row in log["after"]) < 1e-5
    heights = [o["scale"][1] for o in spec["objects"][2:]]
    assert max(heights) > min(heights) + 0.4
    assert fit_bundle(spec, pattern.model_copy(update={"existing": log["keys"]}))[0] is spec
    with pytest.raises(ValueError, match="禁止重复"):
        fit_bundle(spec, pattern)


def test_rebuild_disconnected_linear_instances_retains_ids() -> None:
    spec = _frame()
    spec["arrays"] = [
        {
            "id": "stock",
            "mesh": "pin",
            "material": "steel",
            "count": 9,
            "position": [-1, 0, 0.2],
            "step": [0.25, 0, 0],
            "scale": [0.03, 0.5, 0.03],
        }
    ]
    keys = [o.id for o in prepare_rest(spec)[0].objects]
    fitted, metrics = fit_bundle(spec, _group().model_copy(update={"existing": ["stock"]}))
    assert [o.id for o in prepare_rest(fitted)[0].objects] == keys
    assert max(metrics["before"][0]) > 1
    assert max(max(row) for row in metrics["after"]) < 1e-5
    assert fitted["objects"][:2] == spec["objects"]


def test_edit_scope_excludes_unrelated_repetitions() -> None:
    source = _frame()
    array = {
        "id": "fixtures",
        "mesh": "pin",
        "material": "lacquer",
        "count": 4,
        "position": [-1, 2, -0.3],
        "step": [0.4, 0, 0],
        "scale": [0.03, 0.5, 0.03],
    }
    source["arrays"] = [array]
    proposal, report = fit_bundle(source, _group())
    assert report["changed"] and proposal["arrays"] == [array]
    with pytest.raises(ValueError, match="部分线阵"):
        fit_bundle(source, _group().model_copy(update={"existing": ["fixtures.0.0"]}))


@pytest.mark.parametrize(
    "patch",
    [
        {"existing": ["frame1"]},
        {"material": "absent"},
        {"rails": ["frame1", "frame1"]},
        {"rails": ["frame1", "absent"]},
        {"spread": "y"},
    ],
)
def test_reject_untrusted_recipes(patch: Record) -> None:
    with pytest.raises(ValueError):
        fit_bundle(_frame(), _group().model_copy(update=patch))


@pytest.mark.parametrize("budget,valid", [(10, True), (11, True), (24, False)])
def test_no_more_than_one_intent_request(budget: int, valid: bool) -> None:
    logs: dict[str, bytes] = {}

    def send(_: dict[str, object]) -> dict[str, object]:
        reply = {"bundle": _group().model_dump()} if valid else {}
        return {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(reply)}}],
        }

    task = CreativeSession(
        "两个支撑间配置一组均匀连接杆", send, journal=logs.__setitem__, budget=budget
    )
    spec = _frame()
    result = lace(task, {"members": [{"id": "frame1"}]}, spec)
    assert task.calls == int(budget >= 11)
    assert (result != spec) == (budget >= 11 and valid)
    assert json.loads(logs["lacing.json"])["changed"] == (result != spec)
