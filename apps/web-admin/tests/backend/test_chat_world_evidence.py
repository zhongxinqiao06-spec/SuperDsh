"""用合成的三角网格验证主体实测，无模型、浏览器或人工标注依赖。"""

import json
from copy import deepcopy

import pytest

from toolkits.studio_chat.art_movie import Shots, View
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Camera
from toolkits.studio_chat.world_camera import attach_motion
from toolkits.studio_chat.world_direction import Stage
from toolkits.studio_chat.world_evidence import compare_subject, measure_subject
from toolkits.studio_chat.world_plan import WorldPlan


def _part(name: str, size: list[float], pos: list[float], **extra: object) -> Record:
    return {
        "id": name,
        "mesh": "cuboid",
        "material": "solid",
        "scale": size,
        "position": pos,
        **extra,
    }


def _stage(*parts: Record) -> Stage:
    spec: Record = {
        "width": 576,
        "height": 336,
        "camera": {"eye": [0, 0, 8], "target": [0, 0, 0], "fov": 45},
        "meshes": [{"id": "cuboid", "type": "box"}],
        "materials": [
            {"id": "solid", "color": "#5298af"},
            {"id": "glass", "color": "#345678", "opacity": 0.5},
        ],
        "objects": list(parts),
    }
    views = [
        View(name="侧", camera=Camera(eye=[8, 0, 0], target=[0, 0, 0], fov=45)),
        View(name="顶", camera=Camera(eye=[0, 8, 0], target=[0, 0, 0], fov=45)),
    ]
    slot = {"design": "原型", "base": [0, 0, 0], "size": [1, 1, 1], "color": "#abcdef"}
    plan = WorldPlan.model_validate(
        {
            "title": "测量",
            "concept": "三视图",
            "action": "静止",
            "cameras": [
                spec["camera"],
                *[v.camera for v in views],
                {**spec["camera"], "eye": [0, 0, 7]},
            ],
            "background": "#000000",
            "horizon": "#444444",
            "ambient": 0.3,
            "light": {"direction": [0, 1, 1]},
            "effects": {},
            "slots": [{**slot, "id": "actor", "detail": True}, {**slot, "id": "floor"}],
        }
    )
    track = {"target": "camera", "property": "eye", "keys": [[0, 0, 0, 8], [59, 0, 0, 7]]}
    return Stage(
        plan,
        spec,
        [p["id"] for p in parts],
        Shots.model_validate({"main": "主", "views": views, "tracks": [track]}),
        {},
    )


def test_separated_tilted_rods_with_overlapping_boxes() -> None:
    stage = _stage(
        _part("rod", [3, 0.12, 0.12], [0, 0, 0], rotation=[0, 0, 45]),
        _part("rail", [3, 0.12, 0.12], [-0.25, 0.25, 0], rotation=[0, 0, 45]),
    )
    evidence = measure_subject(stage)
    assert evidence["components"] == [["rod"], ["rail"]]
    assert evidence["parts"][0]["gapShare"] > 0.04
    assert "细长" in evidence["parts"][0]["signals"]
    assert evidence["risks"] and not evidence["violations"]
    assert evidence["views"][0]["axisDeg"] == pytest.approx(45, abs=2)
    assert "mask" not in json.dumps(evidence["summary"], allow_nan=False)
    stage.spec["objects"][1]["position"] = [0, 0.1, 0]
    assert measure_subject(stage)["components"] == [["rod", "rail"]]


def test_self_occlusion_is_distinct_from_environment_and_glass() -> None:
    stage = _stage(_part("subject", [1, 1, 1], [0, 0, 0]), _part("cover", [2, 2, 0.5], [0, 0, 2]))
    result = measure_subject(stage)
    hidden = result["parts"][0]["views"]
    assert hidden[0]["pixels"] > 0 and hidden[0]["exclusive"] == 0
    assert hidden[0]["visibility"] == 0 and hidden[0]["occludedBy"] == "cover"
    assert hidden[1]["visibility"] == 1
    stage.ids = ["subject"]
    behind = measure_subject(stage)
    assert behind["parts"][0]["views"][0]["exclusive"] == hidden[0]["pixels"]
    assert behind["views"][0]["effective"] == 0
    stage.spec["objects"][1]["material"] = "glass"
    glass = measure_subject(stage)
    # 封闭半透明盒有两层透射，主角自身投影不变。
    assert glass["parts"][0]["views"][0]["visibility"] == pytest.approx(0.25, abs=0.001)
    change = compare_subject(behind, glass)
    assert change["views"][0]["iou"] == 1 and change["views"][0]["visibleIou"] == 0
    assert compare_subject(glass, behind)["risks"]
    stage.spec["objects"][0]["material"] = "glass"
    assert measure_subject(stage)["parts"][0]["views"][0]["visibility"] == pytest.approx(
        0.25, abs=0.001
    )


def test_rotating_and_renaming_keeps_geometry_comparable() -> None:
    stage = _stage(_part("beam", [3, 0.5, 0.5], [0, 0, 0]))
    original = deepcopy(stage.spec)
    first = measure_subject(stage)
    assert stage.spec == original
    stage.ids = ["new"]
    stage.spec["objects"][0]["id"] = "new"
    renamed = compare_subject(
        json.loads(json.dumps(first, allow_nan=False)), measure_subject(stage)
    )
    assert renamed["sameCameras"] and not renamed["violations"]
    assert renamed["added"] == ["new"] and renamed["removed"] == ["beam"]
    assert not renamed["retained"] and all(v["iou"] == 1 for v in renamed["views"])
    stage.spec["objects"][0]["rotation"] = [0, 0, 90]
    change = compare_subject(first, measure_subject(stage))["views"][0]
    assert change["axisChangeDeg"] == pytest.approx(90, abs=1)
    assert 0 < change["iou"] < 0.2
    stage.spec["camera"]["fov"] = 40
    incompatible = compare_subject(first, measure_subject(stage))
    assert not incompatible["sameCameras"] and not incompatible["views"]


def test_subpixel_and_missing_parts_are_not_confused() -> None:
    stage = _stage(_part("sliver", [0.001, 0.001, 0.001], [0, 0, 0]))
    measured = measure_subject(stage)
    assert measured["parts"][0]["views"][0]["visibility"] is None
    assert measured["risks"] and not measured["violations"]
    stage.ids.append("missing")
    missing = measure_subject(stage)
    assert missing["violations"] and not missing["risks"]
    assert compare_subject(measured, missing)["violations"]


def test_geometry_follows_motion_and_rejects_comparison_at_different_times() -> None:
    stage = _stage(_part("carriage", [2, 1, 1], [0, 0, 0]))
    stage.spec = attach_motion(stage.spec, stage.ids, {"type": "rigid", "travel": [3, 0, 0]})
    first = measure_subject(stage)
    stage.spec["time"] = 1.5
    later = measure_subject(stage)
    assert later["shape"]["center"] == pytest.approx([1.5, 0, 0])
    assert later["views"][0]["center"][0] > first["views"][0]["center"][0]
    comparison = compare_subject(first, later)
    assert comparison["sameCameras"] and not comparison["views"] and comparison["risks"]


def test_concentric_translucent_shell_does_not_invalidate_inner_object() -> None:
    stage = _stage(
        _part("shell", [3, 3, 3], [0, 0, 0], material="glass"), _part("core", [1, 1, 1], [0, 0, 0])
    )
    evidence = measure_subject(stage)
    assert not evidence["violations"]
    assert evidence["views"][0]["axisDeg"] is None
    core = evidence["parts"][1]
    assert "轮廓内嵌" in core["signals"]
    assert core["views"][0]["visibility"] == pytest.approx(0.5, abs=0.001)


def test_uniform_scaling_does_not_look_like_shape_revision() -> None:
    stage = _stage(_part("plate", [2, 1, 0.1], [0, 0, 0]))
    first = measure_subject(stage)
    stage.spec["objects"][0]["scale"] = [4, 2, 0.2]
    diff = compare_subject(first, measure_subject(stage))["views"][0]
    assert diff["iou"] < 0.3
    assert diff["shapeIou"] > 0.95
