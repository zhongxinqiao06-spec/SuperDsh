"""插入装配从制网前量算、姿态求解到交付复核的无网络回归。"""

from copy import deepcopy
from math import cos, radians, sin

import numpy as np
import pytest

from toolkits.studio_chat.craft_insert import Insertion, insert_evidence
from toolkits.studio_chat.craft_plan import Member
from toolkits.studio_chat.craft_shell_fit import fit_shells, shell_report
from toolkits.studio_chat.craft_shell_mesh import compile_shells, vessel_component
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import prepare_rest


def _sample(
    pose: Record | None = None, *, angle: float | None = None
) -> tuple[Record, Record, Structure]:
    forms: list[Record] = [
        dict(
            id="socket",
            kind="long",
            axis=[0, 1, 0],
            size=[4, 5, 3.2],
            cavity="open",
            sections=[[0.15, 0.9], [0.5, 1], [0.76, 0.76], [0.93, 0.82]],
        )
    ]
    plan: Record = {
        "members": [
            dict(id="socket", tier="core", shape="有底壳体", joint="free", profile="vessel"),
            dict(id="probe", shape="可拔出细杆", joint="insert", parent="socket"),
        ]
    }
    if pose is not None:
        plan["members"][1]["insertPose"] = pose
    if angle is not None:
        a = radians(angle)
        plan["members"][1]["tier"] = "core"
        forms.append(
            dict(
                id="probe",
                kind="long",
                axis=[-sin(a), -cos(a), 0],
                size=[0.12 * cos(a) + 2.4 * sin(a), 2.4 * cos(a) + 0.12 * sin(a), 0.09],
                cavity="none",
                sections=[[0.1, 1], [0.5, 1], [0.9, 1]],
            )
        )
    goals = Structure.model_validate(dict(forms=forms, branches=[], supports=[]))
    sketch = dict(
        id="socket",
        kind="vessel",
        at=[600, 350, 0],
        material="ink",
        ends=[0.8, 1],
        wall=0.1,
        bottom=0.1,
        offset=[0.24, -0.18],
    )
    spec = vessel_component(compile_shells({"pieces": [sketch]}, goals)["pieces"][0], [0, 0, 0], 1)
    spec.update(
        width=240,
        height=140,
        materials=[{"id": "ink", "color": "#235982"}],
        camera={"eye": [0, 3, 7], "target": [0, 0, 0], "fov": 48},
    )
    spec["meshes"].append({"type": "box", "id": "bar"})
    spec["objects"].append(
        dict(id="probe", material="ink", mesh="bar", position=[0, 2.8, 0], scale=[0.12, 2.4, 0.09])
    )
    return spec, plan, goals


def _task() -> CreativeSession:
    return CreativeSession("自主求解", lambda _: pytest.fail("求解器不可请求外部模型"))


@pytest.mark.parametrize(
    "invalid",
    [
        {},
        {"depth": [0, 0.1]},
        {"depth": [0.2, 1]},
        {"depth": [0.8, 0.4]},
        {"depth": [0.1, 0.4], "offset": [0.8, 0.7]},
        {"depth": [0.1, 0.4], "offset": [True, 0]},
        {"depth": [0.1, 0.4], "tilt": [20, 10]},
        {"depth": [0.1, 0.4], "tilt": [0, 90]},
        {"depth": [0.1, 0.4], "tilt": [0, float("nan")]},
        {"depth": [0.1, 0.4], "angle": 12},
    ],
)
def test_pose_contract_rejects_missing_or_ambiguous_inputs(invalid: Record) -> None:
    with pytest.raises(ValueError):
        Insertion.model_validate(invalid)


def test_pose_is_bound_to_one_entry_and_legacy_payload_has_no_defaults() -> None:
    _, plan, target = _sample()
    part = plan["members"][1]
    assert "insertPose" not in Member.model_validate(part).model_dump()
    report = insert_evidence(plan, target)
    assert report["issues"] == [] and report["inserts"][0]["status"] == "pending"
    assert "intent" not in report["inserts"][0]
    part["insertPose"] = {"depth": [0.2, 0.2], "offset": [0, 0]}
    assert Member.model_validate(part).model_dump()["insertPose"] == part["insertPose"]
    for override in ({"joint": "touch"}, {"count": 3}):
        with pytest.raises(ValueError):
            Member.model_validate({**part, **override})
    part["tier"] = "core"
    assert insert_evidence(plan, target)["issues"][0]["code"] == "insert-size"
    part["parent"] = "absent"
    assert insert_evidence(plan, target)["issues"][0]["code"] == "insert-parent"


def test_preflight_exposure_bounds_and_undirected_axis() -> None:
    _, plan, target = _sample(dict(depth=[0.2, 0.65], tilt=[14, 15]), angle=15)
    before = deepcopy(plan)
    evidence = insert_evidence(plan, target)
    assert before == plan and not evidence["issues"]
    item = evidence["inserts"][0]
    assert item["axisTilt"] == pytest.approx(15)
    assert item["requestedDepth"] == pytest.approx([1.0, 3.25])
    assert item["bottomFractionUpperExclusive"] == pytest.approx(0.8)
    assert item["exposureRange"][0] < 0 < item["exposureRange"][1]
    assert item["requiredOuterSections"] == [[0.93, 0.82]]
    assert "innerRadius" not in item
    plan["members"][1]["insertPose"] = dict(depth=[0.48, 0.55], tilt=[22, 23])
    errors = insert_evidence(plan, target)["issues"]
    assert {e["code"] for e in errors} == {"insert-depth", "insert-tilt"}
    assert all(e["id"] == "probe" and e["reason"] for e in errors)


def test_exact_depth_and_actual_lip_center_with_eccentric_vessel() -> None:
    spec, plan, goals = _sample(dict(depth=[0.21, 0.21], offset=[0.24, -0.17], tilt=[0, 0]))
    original = deepcopy(spec)
    assert "偏移" in "".join(shell_report(spec, plan, goals)["issues"])
    result = fit_shells(_task(), spec, plan, goals)
    assert spec == original
    report = shell_report(result, plan, goals)
    assert not report["issues"]
    row = report["vessels"][0]["inserts"][0]
    assert row["insertion"] == pytest.approx(1.05)
    assert row["observed"]["offset"] == pytest.approx([0.24, -0.17], abs=1e-6)
    assert row["observed"]["depth"] == pytest.approx(0.21)
    assert fit_shells(_task(), result, plan, goals) is result
    result["objects"][1]["position"][0] += 0.2
    assert "偏移" in "".join(shell_report(result, plan, goals)["issues"])


def test_tilt_correction_moves_the_entire_rigid_assembly() -> None:
    spec, plan, goals = _sample(
        dict(depth=[0.22, 0.22], offset=[0.22, 0.05], tilt=[10, 14]), angle=12
    )
    spec["objects"].append(
        dict(id="cap", mesh="bar", material="ink", position=[0, 4.1, 0], scale=[0.7, 0.2, 0.4])
    )
    plan["members"].append(dict(id="cap", joint="touch", parent="probe"))
    result = fit_shells(_task(), spec, plan, goals)
    report = shell_report(result, plan, goals)
    assert not report["issues"]
    observed = report["vessels"][0]["inserts"][0]["observed"]
    assert observed["tilt"] == pytest.approx(12, abs=1e-4)
    assert observed["depth"] == pytest.approx(0.22)
    assert observed["offset"] == pytest.approx([0.22, 0.05], abs=1e-6)
    assert result["objects"][1]["rotation"] == result["objects"][2]["rotation"]
    assert result["meshes"] == spec["meshes"]
    _, before = prepare_rest(spec)
    _, after = prepare_rest(result)
    for mesh in (before, after):
        anchors = mesh.triangles[mesh.owner > 0].reshape(-1, 3)
        distances = np.linalg.norm(anchors - anchors[0], axis=1)
        if mesh is before:
            reference = distances
        else:
            assert distances == pytest.approx(reference, abs=1e-6)
    result["objects"][1]["rotation"] = [0, 0, 0]
    assert "倾角" in "".join(shell_report(result, plan, goals)["issues"])


def test_secondary_tilt_uses_existing_direction_without_guessing_azimuth() -> None:
    spec, plan, goals = _sample(dict(depth=[0.14, 0.22], tilt=[6, 9]))
    assert fit_shells(_task(), spec, plan, goals) is spec
    spec["objects"][1]["rotation"] = [-18, 0, 0]
    solved = fit_shells(_task(), spec, plan, goals)
    checked = shell_report(solved, plan, goals)
    assert not checked["issues"]
    observed = checked["vessels"][0]["inserts"][0]["observed"]
    assert observed["tilt"] == pytest.approx(9, abs=1e-4)
    assert observed["axis"][2] < 0


def test_near_gimbal_lock_preserves_exact_tilt_during_pose_serialization() -> None:
    spec, plan, goals = _sample(
        dict(depth=[0.14, 0.14], offset=[-0.05, 0.06], tilt=[13, 13]), angle=13
    )
    spec["objects"][1].update(position=[0.48, 0.95, 1.26], rotation=[53.873, -63.582, 41.341])
    solved = fit_shells(_task(), spec, plan, goals)
    assert not shell_report(solved, plan, goals)["issues"]


def test_explicit_entry_displaces_only_the_unconstrained_occupant() -> None:
    spec, plan, goals = _sample()
    start = shell_report(spec, plan, goals)
    assert not start["issues"]
    part = spec["objects"][1]
    shell = spec["objects"][0]
    scale = np.asarray(shell["scale"])[[0, 2]]
    center = np.asarray(shell["position"])[[0, 2]] + 0.5 * scale * np.array([0.24, -0.18])
    offset = ((np.asarray(part["position"])[[0, 2]] - center) / (0.9 * scale)).tolist()
    for name, x in [("fixed", 0.58), ("clear", -0.64)]:
        spec["objects"].append({**part, "id": name, "position": [x, 2.8, 0]})
        plan["members"].append({**plan["members"][1], "id": name})
    plan["members"][2]["insertPose"] = dict(depth=[0.18, 0.18], offset=offset)
    solved = fit_shells(_task(), spec, plan, goals)
    assert not shell_report(solved, plan, goals)["issues"]
    assert solved["objects"][2]["position"] == pytest.approx(part["position"], abs=1e-6)
    assert solved["objects"][1]["position"] != part["position"]
    assert solved["objects"][3] == spec["objects"][3]


def test_two_explicit_entries_cannot_silently_share_the_same_space() -> None:
    spec, plan, goals = _sample(dict(depth=[0.16, 0.16], offset=[0, 0]))
    spec["objects"].append({**spec["objects"][1], "id": "twin", "position": [0.35, 2.6, 0]})
    plan["members"].append({**plan["members"][1], "id": "twin"})
    assert fit_shells(_task(), spec, plan, goals) is spec
    assert shell_report(spec, plan, goals)["issues"]


def test_existing_cross_group_constraints_cannot_be_broken_by_pose_solver() -> None:
    spec, plan, goals = _sample(dict(depth=[0.21, 0.21], offset=[0.1, 0], tilt=[10, 15]), angle=12)
    plan["chains"] = [{"parts": ["socket", "probe"]}]
    assert fit_shells(_task(), spec, plan, goals) is spec


def test_ambiguous_principal_axis_cannot_certify_a_requested_tilt() -> None:
    spec, plan, goals = _sample(dict(depth=[0.04, 0.1], tilt=[0, 10]))
    spec["objects"][1].update(position=[0, 2.5, 0], scale=[0.5, 0.5, 0.5])
    report = shell_report(spec, plan, goals)
    assert "唯一" in "".join(report["issues"])
    assert fit_shells(_task(), spec, plan, goals) is spec


def test_repeated_insert_group_keeps_each_instance_and_shared_depth() -> None:
    spec, plan, goals = _sample(dict(depth=[0.21, 0.21], tilt=[0, 1]))
    spec["arrays"] = [{**spec["objects"].pop(), "count": 3, "step": [0.2, 0, 0]}]
    plan["members"][1]["count"] = 3
    solved = fit_shells(_task(), spec, plan, goals)
    checked = shell_report(solved, plan, goals)
    assert not checked["issues"]
    rows = checked["vessels"][0]["inserts"]
    assert [r["id"] for r in rows] == ["probe.0.0", "probe.0.1", "probe.0.2"]
    assert [r["observed"]["depth"] for r in rows] == pytest.approx([0.21] * 3)
    assert solved["arrays"][0]["step"] == spec["arrays"][0]["step"]


@pytest.mark.parametrize(
    "pose",
    [
        dict(depth=[0.91, 0.94]),
        dict(depth=[0.22, 0.26], offset=[0.998, 0]),
        dict(depth=[0.24, 0.18]),
        dict(depth=[0.48, 0.53]),
    ],
)
def test_infeasible_slots_do_not_rewrite_the_contract_or_original(pose: Record) -> None:
    spec, plan, goals = _sample(pose)
    original = deepcopy((spec, plan))
    assert shell_report(spec, plan, goals)["issues"]
    assert fit_shells(_task(), spec, plan, goals) is spec
    assert original == (spec, plan)
