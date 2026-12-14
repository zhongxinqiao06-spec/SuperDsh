"""独立装配与接合管线的端到端合成回归，全程离线。"""

import json
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_engineer import compile_assembly, engineer
from toolkits.studio_chat.craft_inspection import (
    brief_evidence,
    guard_form,
    inspect_form,
    side_view,
)
from toolkits.studio_chat.craft_join import close_seams, settle
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import joint_gaps
from toolkits.studio_chat.scene_geometry import prepare_rest


def _lens(**options: object) -> Lens:
    return Lens.model_validate(
        {
            "title": "组装",
            "concept": "离线检查",
            "rect": [240, 130, 960, 490],
            "silhouette": "支架",
            "form": "assembly",
            "motion": "rigid",
            "horizonY": 330,
            "groundY": 650,
            "fov": 50,
            "sky": "#102040",
            "horizon": "#6788ab",
            "fog": "#bbbbbb",
            "extinction": 0.1,
            "ambient": 0.3,
            "bloom": 0.1,
            "sun": {"direction": [1, 1, 1]},
            "ground": "solid",
            "floorColor": "#246688",
            "wave": 0.1,
            "reflection": 0.5,
            **options,
        }
    )


def _raw(**options: object) -> Record:
    return {
        "materials": [{"id": "steel", "color": "#ccbb88"}],
        "pieces": [
            {
                "id": "shell",
                "material": "steel",
                "kind": "box",
                "size": [40, 40, 40],
                "at": [0, 0, 0],
            },
            {
                "id": "core",
                "material": "steel",
                "kind": "sphere",
                "size": [12, 12, 12],
                "at": [0, 0, 0],
            },
        ],
        **options,
    }


def _row() -> Record:
    spec = _lens().world()
    spec.update(
        width=240,
        height=140,
        materials=_raw()["materials"],
        meshes=[{"type": "box", "id": "box"}],
        objects=[
            {"id": key, "mesh": "box", "material": "steel", "position": [x, 5, -20]}
            for x, key in [(0, "base"), (1.18, "part"), (2.18, "end")]
        ],
    )
    return spec


def _no_request(_: Record) -> Record:
    raise AssertionError("离线检查不应发送请求")


def test_reject_solve_that_breaks_a_previously_attached_joint() -> None:
    spec = _row()
    saved = deepcopy(spec)
    links = [("part", "base"), ("end", "part")]
    result, steps = close_seams(spec, links)
    assert saved == result == spec and len(steps) == 1
    assert "断开" in steps[0]["attempts"][-1]["reason"]
    changed, log = close_seams(spec, [("base", "part"), ("end", "part")])
    assert changed != spec and spec == saved and log[0]["method"] == "snap"
    assert max(joint_gaps(changed, links)) < 1e-5
    assert close_seams(changed, links) == (changed, [])


@pytest.mark.parametrize("space", [0.0, 0.05, 0.9])
def test_whole_assembly_carries_chain_without_increasing_a_gap(space: float) -> None:
    spec = _row()
    spec["objects"][-1]["position"][0] += space
    spec["objects"].append({**spec["objects"][-1], "id": "cap", "position": [3.18 + space, 5, -20]})
    saved = deepcopy(spec)
    links = [("part", "base"), ("end", "part"), ("cap", "end")]
    result, steps = close_seams(spec, links, assembly=True)
    assert spec == saved and result["objects"][0] == spec["objects"][0]
    assert steps[0]["carried"] == ["cap", "end"]
    gaps = joint_gaps(result, links)
    assert max(gaps[0], gaps[2]) < 1e-5 and gaps[1] <= space + 1e-5
    assert result["meshes"] == saved["meshes"]
    assert close_seams(result, links, assembly=True)[0] == result


def test_whole_assembly_keeps_repeated_dependents_in_place() -> None:
    spec = _row()
    spec["objects"].append({**spec["objects"][-1], "id": "end.radial.1", "position": [1, 4, -20]})
    links = [("part", "base"), ("end", "part")]
    result, steps = close_seams(spec, links, assembly=True)
    assert result == spec and "阵列" in steps[0]["attempts"][-1]["reason"]


def test_curve_extension_preserves_its_far_connection() -> None:
    spec = _row()
    spec["meshes"].append(
        {"id": "wire", "type": "tube", "path": [[0, 0, 0], [1, 0, 0]], "radius": 0.1}
    )
    item = spec["objects"][1]
    item.update(mesh="wire", position=[0.68, 5, -20])
    links = [("part", "base"), ("end", "part")]
    result, steps = close_seams(spec, links)
    assert steps[0]["method"] == "extend" and result["objects"] == spec["objects"]
    assert result["meshes"][1]["path"][-1] == [1, 0, 0]
    assert max(joint_gaps(result, links)) < 1e-5


def test_inspection_distinguishes_absent_occluded_and_floating_features() -> None:
    lens = _lens()
    covered = compile_assembly(lens, _raw())
    frame = compile_assembly(lens, _raw(frames=["shell"]))
    plan = {
        "members": [
            {"id": key, "parent": "shell", "joint": "loose", "show": True}
            for key in ["core", "absent"]
        ]
    }
    front = inspect_form(covered, plan, None, lens.rect)
    open_view = inspect_form(frame, plan, None, lens.rect)
    assert front["absent"] == ["absent"] and front["hidden"] == ["core"] and not front["joints"]
    assert not open_view["hidden"] and guard_form(open_view, front)
    assert not guard_form(front, open_view)
    assert any(
        row[0] == "core"
        for row in brief_evidence(front)[
            "遮挡[id,正面投影像素,正面透过率,挡在前面的件,侧面透过率,侧遮挡件]"
        ]
    )
    assert side_view(frame)["camera"]["eye"] != frame["camera"]["eye"]


@pytest.mark.parametrize(
    "support,ground,ratio",
    [
        ("standing", "solid", 0.0),
        ("standing", "water", 0.0),
        ("floating", "solid", 0.0),
        ("floating", "water", -0.08),
    ],
)
def test_support_translates_the_complete_assembly(support: str, ground: str, ratio: float) -> None:
    lens = _lens(ground=ground)
    raw = _raw(yaw=30)
    raw["pieces"][1]["at"] = [10, 25, 0]
    initial = prepare_rest(compile_assembly(lens, raw))[1].triangles
    final = prepare_rest(compile_assembly(lens, {**raw, "support": support}))[1].triangles
    y = final[..., 1]
    assert float(y.min()) == pytest.approx(float(np.ptp(y)) * ratio, abs=2e-6)
    np.testing.assert_allclose(final[..., ::2], initial[..., ::2], atol=1e-6)
    assert float(np.ptp(y - initial[..., 1])) < 3e-6


def test_guard_requires_high_confidence_and_common_features() -> None:
    old: Record = {
        "silhouette": {"confidence": 0.6, "error": 0.1},
        "front": {"objects": [{"id": "a"}]},
        "hidden": [],
        "joints": [{"child": "a", "parent": "b", "relative": 0.005}],
    }
    new = deepcopy(old)
    new["silhouette"]["error"] = 0.102
    assert not guard_form(old, new)
    new["silhouette"]["error"] = 0.104
    assert guard_form(old, new)
    new["silhouette"] = {}
    assert guard_form(old, new)
    new = deepcopy(old)
    new["silhouette"]["error"] = 0.2
    new["hidden"] = ["a"]
    new["joints"][0]["relative"] = 0.06
    assert len(guard_form(old, new)) == 3
    old["silhouette"]["confidence"] = 0.59
    new["front"]["objects"] = [{"id": "new"}]
    new["joints"] = []
    assert not guard_form(old, new)


def test_settle_records_structural_evidence_without_requests() -> None:
    logs: dict[str, bytes] = {}
    session = CreativeSession("装配", _no_request, journal=logs.__setitem__)
    plan = {"members": [{"id": "base", "joint": "touch", "parent": "part", "show": True}]}
    source = _row()
    result = settle(session, _lens(), plan, source)
    assert result != source and json.loads(logs["fit-decision.json"])["changed"]
    assert json.loads(logs["fit-before.json"])["joints"][0]["relative"] > 0.01
    assert json.loads(logs["fit-result.json"])["joints"][0]["relative"] < 1e-4
    assert logs["fit-source.png"].startswith(b"\x89PNG")


def test_assembly_preserves_budget_and_skips_organic_candidates() -> None:
    logs: dict[str, bytes] = {}
    hero = _row()
    for lens, budget in [(_lens(), 17), (_lens(form="organic"), 32)]:
        task = CreativeSession("装配", _no_request, journal=logs.__setitem__, budget=budget)
        assert engineer(task, lens, {}, hero, []) == hero and not logs
    with pytest.raises(ValueError):
        compile_assembly(_lens(), _raw(frames=["shell", "shell"]))


def test_joint_solve_rejects_geometry_above_subject_budget() -> None:
    source = _row()
    source["meshes"].append({"id": "ball", "type": "sphere", "segments": 48})
    source["arrays"] = [
        {
            "id": "extras",
            "mesh": "ball",
            "material": "steel",
            "position": [0, 10, -20],
            "step": [1.5, 0, 0],
            "count": 9,
        }
    ]
    assert len(prepare_rest(source)[1].triangles) > 18500
    result, journal = close_seams(source, [("base", "part")])
    assert result == source and "预算" in journal[0]["attempts"][-1]["reason"]


@pytest.mark.parametrize("recover", [False, True])
def test_optional_frame_recovery_requires_valid_underlying_geometry(recover: bool) -> None:
    logs: dict[str, bytes] = {}
    raw = _raw(frames=["missing"])
    if not recover:
        raw["pieces"][0]["size"] = [0, 1, 2]
    calls = 0

    def respond(_: Record) -> Record:
        nonlocal calls
        calls += 1
        vote = {
            "choice": "A",
            "passed": False,
            "remaining": ["需要复查外形"],
            "reason": "两者投影不同，保留候选。",
        }
        return {
            "model": "deepseek-flash",
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": json.dumps(raw if calls <= 4 else vote)},
                }
            ],
        }

    task = CreativeSession("装配", respond, journal=logs.__setitem__)
    reviews: list[Record] = []
    hero = _row()
    result = engineer(task, _lens(), {}, hero, reviews)
    assert reviews
    if recover:
        receipt = json.loads(logs["solid-recovery.json"])
        assert receipt["rejectedFrames"] == ["missing"] and not receipt["result"]["frames"]
        assert "assembly-solid-measured.json" in logs and calls == 5
    else:
        assert "solid-recovery.json" not in logs and calls == 4 and result == hero
