"""空间设计到连续实体的跨模块验收；投票只用于模拟独立审核接口。"""

import json
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_articulation import chain_report
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_expectations import Expectations
from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_rig import RigState, build_rig
from toolkits.studio_chat.craft_rig_design import RigDraft, enabled
from toolkits.studio_chat.craft_rig_layout import layout_rig
from toolkits.studio_chat.craft_rig_mesh import coarse_measure, mesh_rig
from toolkits.studio_chat.craft_rig_rebuild import alternate_entries, rebuild_proxy
from toolkits.studio_chat.craft_shell_fit import _spatial_gap
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.workspace import encode, sha


def _lens() -> Lens:
    return Lens.model_validate(
        dict(
            title="装配验证",
            concept="关节",
            rect=[220, 180, 680, 450],
            silhouette="铰接连杆",
            form="assembly",
            motion="rigid",
            horizonY=200,
            groundY=610,
            fov=52,
            sky="#778899",
            horizon="#778899",
            fog="#bbccee",
            extinction=0,
            ambient=0.4,
            sun=dict(direction=[1, 1, -1]),
            bloom=0,
            ground="solid",
            floorColor="#999999",
            wave=0,
            reflection=0,
        )
    )


def _sample() -> tuple[Record, Structure, Record, Expectations, Record]:
    members = [
        dict(
            id=k,
            shape="折叠关节",
            tier="core",
            profile="rod",
            faces=1600,
            show=True,
            **(dict(joint="touch", parent=p) if p else {}),
        )
        for k, p in (("body", None), ("a", "body"), ("b", "a"))
    ]
    plan = validated_plan(
        dict(
            proportions="长杆绕接点展开",
            members=members,
            chains=[dict(parts=["a", "b"], lengths=[42, 44])],
        )
    )
    targets = Structure.model_validate(
        dict(
            forms=[
                dict(id=k, axis=axis, size=size, sections="constant", cavity="none", kind="long")
                for k, axis, size in (
                    ("body", [0, 1, 0], [20, 100, 20]),
                    ("a", [1, 0, 0], [42, 6, 6]),
                    ("b", [0, 1, 0], [6, 44, 6]),
                )
            ],
            branches=[],
            supports=[],
        )
    )
    design: Record = dict(
        frame="world",
        materials=[dict(id="metal", color="#ddbbaa")],
        parts={
            "body": dict(center=[0, 0, 0], material="metal"),
            "a": dict(center=[31, 0, 0], start=[10, 0, 0], material="metal"),
            "b": dict(center=[52, 22, 0], material="metal"),
        },
    )
    needs = Expectations.model_validate(
        dict(
            roles=[
                dict(id="body", count=1, feature="轴身", core=True),
                dict(id="links", count=1, feature="关节", core=True, parts=["a", "b"]),
            ],
            relations=[dict(kind="touch", base="body", members=["links"])],
            ratios=[dict(left="links", dim="length", right="body", ref="y", low=0.8, high=0.95)],
        )
    )
    return plan, targets, design, needs, dict(bindings={"body": ["body"], "links": ["a", "b"]})


def _session(*rows: Record, budget: int = 8) -> tuple[CreativeSession, dict[str, bytes]]:
    replies = iter(rows)
    files: dict[str, bytes] = {}

    def send(_: Record) -> Record:
        return dict(
            model="deepseek-flash",
            choices=[dict(message=dict(content=json.dumps(next(replies))), finish_reason="stop")],
        )

    return CreativeSession("铰接结构", send, journal=files.__setitem__, budget=budget), files


def test_true_geometry_passes_both_densities() -> None:
    plan, t, raw, needs, book = _sample()
    frozen = deepcopy((plan, t, raw))
    assert enabled(plan, t)
    task, files = _session(raw)
    scene, _, result, receipt = build_rig(task, _lens(), plan, t, book, needs, RigState(), None)
    assert receipt["passed"] and task.calls == 1
    assert json.loads(files["rig-compiled.json"])["approval"] == sha(encode(receipt))
    assert not chain_report(scene, plan, result)["issues"]
    assert json.loads(files["rig-probe-1.json"])["coarse"]["faces"] < len(
        prepare_rest(scene)[1].owner
    )
    assert (plan, t, raw) == frozen


@pytest.mark.parametrize(
    "key", ["members", "radius", "axis", "frame", "duplicate", "unknown", "extra", "internal"]
)
def test_invalid_rig_is_rejected_without_geometry(key: str) -> None:
    plan, t, raw, needs, book = _sample()
    if key == "members":
        raw["members"] = []
    elif key == "frame":
        del raw["frame"]
    elif key == "duplicate":
        raw["materials"] *= 2
    elif key == "unknown":
        raw["parts"]["a"]["material"] = "unknown"
    elif key == "extra":
        raw["parts"]["extra"] = raw["parts"]["a"]
    elif key == "internal":
        raw["parts"]["a"]["end"] = [3, 0, 0]
    else:
        raw["parts"]["a"][key] = [0, 0, 0]
    task, files = _session(raw, budget=2)
    with pytest.raises(InvalidCandidate):
        build_rig(task, _lens(), plan, t, book, needs, RigState(), None)
    assert "rig-compiled.json" not in files and not any("probe" in f for f in files)


@pytest.mark.parametrize("kind", ["missing", "array", "detail", "hole", "simple"])
def test_does_not_steal_nonrig_subjects(kind: str) -> None:
    plan, t, *_ = _sample()
    if kind == "missing":
        t.forms.pop()
    if kind == "array":
        plan["members"][-1]["count"] = 2
    if kind == "detail":
        plan["members"].append(dict(id="detail", tier="detail"))
    if kind == "hole":
        t.forms[0].cavity = "through"
    if kind == "simple":
        del plan["chains"]
    assert not enabled(plan, t)


def test_rebuilt_chain_cannot_move_fixed_goal_or_mutate_source() -> None:
    plan, t, raw, _, _ = _sample()
    raw["parts"]["b"]["axis"] = [-1, 0.01, 0]
    draft = RigDraft.model_validate(raw)
    earlier = layout_rig(plan, t, draft)
    assert any("折返" in f for f in earlier.issues())
    corrected, log = rebuild_proxy(plan, t, earlier)
    assert log["adopted"] and len(log["trials"]) <= 12
    assert not corrected.issues()
    assert corrected.rig["chains"][0]["lengths"] == pytest.approx([42, 44])
    assert corrected.rig["parts"]["a"]["start"] == [10, 0, 0]
    assert earlier.design == draft and earlier.proxy["score"] < corrected.proxy["score"]
    raw["parts"]["b"]["end"] = [8, 0, 0]
    locked = layout_rig(plan, t, RigDraft.model_validate(raw))
    assert not rebuild_proxy(plan, t, locked)[1]["adopted"]


def test_ik_repeated_application_keeps_endpoints_and_closed_chain() -> None:
    plan, t, raw, _, _ = _sample()
    raw["parts"]["b"]["end"] = [50, 46, 4]
    selected = layout_rig(plan, t, RigDraft.model_validate(raw))
    assert not selected.rig["issues"] and selected.rig["chains"][0]["anchorError"] < 1e-6
    assert selected.targets != t
    assert selected.rig["parts"]["b"]["end"] == pytest.approx([50, 46, 4])
    scene, _ = mesh_rig(plan, selected, _lens(), coarse=False)
    assert not chain_report(scene, plan, selected.targets)["issues"]


def test_world_vs_board_points_are_converted_once() -> None:
    _, _, raw, _, _ = _sample()
    draft = RigDraft.model_validate(raw)
    raw["frame"] = "board"
    for data in raw["parts"].values():
        for k in ["center", "start"]:
            if k in data:
                x, y, z = data[k]
                data[k] = [x + 600, 350 - y, z]
    other = RigDraft.model_validate(raw)
    assert draft.anchors() == other.anchors() == other.anchors()
    assert other.parts["b"].center == [652, 328, 0]


def test_budget_failure_and_unreachable_goal_stop_early() -> None:
    plan, t, raw, needs, book = _sample()
    task, files = _session(budget=1)
    with pytest.raises(InvalidCandidate):
        build_rig(task, _lens(), plan, t, book, needs, RigState(), None)
    assert task.calls == 0 and not files
    raw["parts"]["b"]["end"] = [400, 400, 0]
    task, files = _session(raw, budget=2)
    with pytest.raises(InvalidCandidate):
        build_rig(task, _lens(), plan, t, book, needs, RigState(), None)
    log = json.loads(files["rig-probe-1.json"])
    assert log["issues"] and "coarse" not in log and "rig-compiled.json" not in files


@pytest.mark.parametrize("mode", ["failed", "alias", "success"])
def test_independent_approval_precedes_fine_subdivision(mode: str) -> None:
    plan, t, raw, needs, book = _sample()
    raw["parts"]["b"]["axis"] = [0.2, 1, 0]
    vote = dict(
        checks=dict.fromkeys(
            ["anatomy", "proportions", "branches", "support", "openings"], "已核对"
        ),
        passed=mode != "failed",
        defects=["末端位置错误"] if mode == "failed" else [],
        bindings=book["bindings"] if mode != "alias" else dict(body=["body"], links=["b", "a"]),
    )
    task, files = _session(raw, vote)
    if mode == "success":
        build_rig(task, _lens(), plan, t, book, needs, RigState(), None)
    else:
        with pytest.raises(InvalidCandidate):
            build_rig(task, _lens(), plan, t, book, needs, RigState(), None)
    assert json.loads(files["rig-approval.json"])["passed"] == (mode == "success")
    assert ("rig-compiled.json" in files) == (mode == "success")
    assert t.forms[2].axis == [0, 1, 0]


def _socket() -> tuple[Record, Structure, RigDraft]:
    plan: Record = {
        "members": [
            dict(id="base", tier="core", shape="容器", joint="free", profile="vessel", faces=2200)
        ],
        "chains": [],
        "joints": [],
    }
    forms: list[Record] = [
        dict(
            id="base",
            kind="long",
            axis=[0, 1, 0],
            size=[120, 160, 120],
            cavity="open",
            sections="constant",
        )
    ]
    pieces: Record = {
        "base": dict(
            material="wood", center=[0, 80, 0], kind="vessel", ends=[0.8, 0.8], bottom=0.1, wall=0.1
        )
    }
    for side, k in [(-1, "p"), (1, "q")]:
        pose = dict(depth=[0.25, 0.35], offset=[side * 0.14, 0], tilt=[6, 25])
        plan["members"].append(
            dict(
                id=k,
                profile="rod",
                joint="insert",
                parent="base",
                insertPose=pose,
                shape="长杆",
                tier="core",
                faces=920,
            )
        )
        forms.append(
            dict(
                id=k,
                kind="long",
                axis=[0, 1, 0],
                size=[5, 210, 5],
                sections="constant",
                cavity="none",
            )
        )
        pieces[k] = dict(
            material="wood", center=[side * 10, 180, 0], axis=[side * 0.23, 1, 0], radius=[2.5, 2.5]
        )
    draft = RigDraft.model_validate(
        dict(parts=pieces, materials=[dict(id="wood", color="#cc9977")])
    )
    return plan, Structure.model_validate(dict(forms=forms, supports=[], branches=[])), draft


def test_insert_azimuth_reconstruction_needs_separation_and_preserves_slots() -> None:
    plan, t, draft = _socket()
    earlier = deepcopy((plan, t, draft))
    b = layout_rig(plan, t, draft)
    e = coarse_measure(plan, b, _lens())
    assert e["issues"] and "无法证明分离" in e["issues"][0]
    options = list(alternate_entries(plan, b, e))
    assert 0 < len(options) <= 3
    repaired = layout_rig(plan, t, options[0])
    evidence = coarse_measure(plan, repaired, _lens())
    assert not repaired.issues() and not evidence["issues"]
    for item in evidence["shell"]["vessels"][0]["inserts"]:
        assert item["observed"]["offset"] == pytest.approx(item["intent"]["offset"], abs=1e-4)
        assert item["observed"]["tilt"] == pytest.approx(12.9528, abs=0.01)
    assert not list(alternate_entries(plan, repaired, evidence))
    assert (plan, t, draft) == earlier
    plan["members"][1]["insertPose"].pop("offset")
    assert not list(alternate_entries(plan, b, e))


def test_oblique_separation_requires_every_vertex_on_correct_side() -> None:
    a = np.array([[-2, -2, 0], [2, 2, 0], [-2, -2, 1], [2, 2, 1]], dtype=float)
    b = a + [-0.3, 0.3, 0]
    assert _spatial_gap(a, b) > 0.4
    assert _spatial_gap(a, a) <= 0
    assert _spatial_gap(a, np.vstack((b, a[0]))) <= 1e-9
    assert _spatial_gap(a, np.zeros_like(a)) == 0


def test_plane_projection_preserves_authored_normal_and_draft() -> None:
    plan, t, raw, _, _ = _sample()
    plan["chains"] = []
    plan["members"][2]["profile"] = "sheet"
    t.forms[2].kind = "normal"
    t.forms[2].axis = [0, 0, 1]
    t.forms[2].size = [18, 44, 4]
    raw["parts"]["b"]["chord"] = [0, 1, 0.05]
    raw["parts"]["a"].pop("start")
    draft = RigDraft.model_validate(raw)
    solved = layout_rig(plan, t, draft)
    assert solved.design.parts["b"].chord == pytest.approx([0, 1, 0])
    assert draft.parts["b"].chord == [0, 1, 0.05]
    assert solved.targets.forms[2].axis == [0, 0, 1]
    draft.parts["b"].chord = [0, 0, 1]
    with pytest.raises(ValueError, match="垂直"):
        layout_rig(plan, t, draft)
    draft.parts["a"].normal = [0, 1, 0]
    with pytest.raises(ValueError, match="薄片"):
        layout_rig(plan, t, draft)
