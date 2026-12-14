"""重复件接合的离线几何检查。验证不拆散阵列、不改变间距、不扩大其他声明连接。"""

import json
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_repeat_fit import seat, series_members
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import joint_gaps


def _scene() -> Record:
    return {
        "width": 240,
        "height": 140,
        "camera": {"eye": [0, 3, 10], "target": [0, 0, 0]},
        "materials": [{"id": "paint", "color": "#ddcc88"}],
        "meshes": [{"id": "box", "type": "box"}, {"id": "post", "type": "cylinder"}],
        "objects": [{"id": "base", "mesh": "post", "position": [0, 0, 0], "material": "paint"}],
    }


def _plan() -> Record:
    return {
        "members": [
            {"id": "base", "parent": None, "joint": "free", "show": True},
            {"id": "arr", "parent": "base", "joint": "touch", "show": True},
        ]
    }


def _circle() -> Record:
    spec = _scene()
    for i, (x, z) in enumerate([(0.32, 0), (0, -0.32), (-0.32, 0), (0, 0.32)]):
        spec["objects"].append(
            {
                "id": "arr" + (f".radial.{i}" if i else ""),
                "mesh": "box",
                "position": [x, 0.63, z],
                "rotation": [0, i * 90, 0],
                "scale": [0.2, 0.2, 0.2],
                "material": "paint",
            }
        )
    return spec


def _run(spec: Record, plan: Record) -> tuple[Record, Record]:
    def reject(_: Record) -> Record:
        raise AssertionError("不允许调用模型")

    snapshot = deepcopy(spec)
    log: dict[str, bytes] = {}
    task = CreativeSession("合成验证", reject, journal=log.__setitem__)
    result = seat(task, plan, spec)
    assert not task.calls and snapshot == spec
    return result, json.loads(log["repeat-fit.json"])


def test_shared_axial_support_keeps_full_pattern() -> None:
    scene = _circle()
    pairs = [(o["id"], "base") for o in scene["objects"][1:]]
    assert min(joint_gaps(scene, pairs)) > 0.01
    result, audit = _run(scene, _plan())
    assert audit["changed"] and audit["attempts"][0]["method"] == "axial"
    assert result["objects"][1:] == scene["objects"][1:]
    assert max(joint_gaps(result, pairs)) < 1e-5
    assert _run(result, _plan())[0] == result


@pytest.mark.parametrize("kind", ["unbalanced", "too_far", "connected", "incomplete"])
def test_radial_rejects_unstable_or_detaching_alignment(kind: str) -> None:
    scene, plan = _circle(), _plan()
    if kind == "unbalanced":
        scene["objects"][1]["position"][1] *= -1
    elif kind == "too_far":
        for o in scene["objects"][1:]:
            o["position"][1] += 1.5
    elif kind == "incomplete":
        scene["objects"][1]["mesh"] = "post"
    else:
        scene["objects"].append(
            {"id": "floor", "mesh": "box", "material": "paint", "position": [0, -1, 0]}
        )
        plan["members"][0].update(parent="floor", joint="touch")
    result, audit = _run(scene, plan)
    assert result == scene and not audit["changed"]


def test_declared_group_can_move_as_a_whole_when_support_is_locked() -> None:
    scene, plan = _circle(), _plan()
    scene["objects"].append(
        {"id": "floor", "mesh": "box", "material": "paint", "position": [0, -1, 0]}
    )
    plan["members"][0].update(parent="floor", joint="touch")
    plan["members"][1]["count"] = 4
    result, audit = _run(scene, plan)
    assert audit["changed"] and audit["attempts"][0]["method"] == "group"
    assert result["objects"][0] == scene["objects"][0]
    assert result["objects"][-1] == scene["objects"][-1]
    offsets = np.asarray([r["position"] for r in result["objects"][1:-1]]) - np.asarray(
        [r["position"] for r in scene["objects"][1:-1]]
    )
    assert np.max(np.ptp(offsets, axis=0)) < 1e-7
    assert max(joint_gaps(result, [(o["id"], "base") for o in scene["objects"][1:-1]])) < 1e-5


@pytest.mark.parametrize("step", [0.3, 0.8])
def test_stack_preserves_pitch_and_does_not_bridge_large_gaps(step: float) -> None:
    scene, plan = _scene(), _plan()
    scene["objects"][0]["mesh"] = "box"
    ids = ["leaf1", "leaf2", "leaf3"]
    for i, key in enumerate(ids):
        scene["objects"].append(
            {
                "id": key,
                "mesh": "box",
                "material": "paint",
                "position": [0.6 + i * step, 0, 0],
                "scale": [0.15, 0.8, 0.8],
            }
        )
    plan["identity"] = [
        {"id": "base", "status": "direct", "instances": ["base"]},
        {"id": "arr", "status": "split", "instances": ids},
    ]
    assert series_members(plan, scene) == set(ids)
    result, audit = _run(scene, plan)
    assert audit["changed"] == (step < 0.5)
    assert [o["position"] for o in result["objects"]] == [o["position"] for o in scene["objects"]]
    if audit["changed"]:
        attempts = audit["attempts"][0]
        assert min(attempts["adjacentBefore"]) > 0 and max(attempts["adjacentAfter"]) == 0
        np.testing.assert_allclose([o["scale"][0] for o in result["objects"][1:]], step, rtol=0.001)
        assert attempts["after"][-1] > 0
    else:
        assert result == scene
