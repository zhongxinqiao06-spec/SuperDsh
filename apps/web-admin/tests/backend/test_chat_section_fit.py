"""以椭圆放样与回转母线复验实切修正、接合保护和不可逆解的回退，全程离线。"""

import json
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_plan import Blueprint
from toolkits.studio_chat.craft_section_curve import _guard_transition
from toolkits.studio_chat.craft_section_fit import (
    _preserved,
    _proposal,
    fit_initial_sections,
    fit_sections,
)
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.scene_sweep import _interpolate
from toolkits.studio_chat.workspace import encode, sha


def _fixture(protection: str = "") -> tuple[Record, Record, Structure]:
    profile = [[x, 0, 0, 1, 0.5] for x in (-4, -3.2, -2, 0, 2, 3.2, 4)]
    spec: Record = {
        "width": 192,
        "height": 112,
        "camera": {"eye": [0, 2, 11], "target": [0, 0, 0]},
        "materials": [{"id": "gold", "color": "#778844"}],
        "meshes": [
            dict(id="spine", type="loft", segments=12, steps=2, axis=[0, 1, 0], sections=profile)
        ],
        "objects": [dict(id="core", mesh="spine", material="gold", position=[0, 0, 0])],
    }
    parts = [dict(id="core", tier="core", shape="椭圆杆")]
    joints = []
    supports = []
    if protection:
        spec["meshes"].append(dict(id="foot", type="box"))
        # 两承台分别贴在径向收窄的真实剖面下缘，收窄后会产生可测的脱离。
        for key, x in (("left", -3.2), ("right", 3.2)):
            spec["objects"].append(
                dict(
                    id=key,
                    mesh="foot",
                    material="gold",
                    position=[x, -1.3, 0],
                    scale=[0.4, 0.6, 0.4],
                )
            )
            parts.append(dict(id=key, tier="support", shape="支撑"))
            if protection == "joint":
                joints.append(dict(child="core", parent=key, end="body"))
        if protection == "bearing":
            supports.append(dict(load="core", bases=["left", "right"]))
    plan = Blueprint.model_validate(
        dict(proportions="合成夹具", members=parts, joints=joints)
    ).model_dump()
    form = dict(
        id="core",
        size=[8, 2, 1],
        axis=[1, 0, 0],
        kind="long",
        cavity="none",
        sections=[[0.1, 0.5], [0.5, 1], [0.9, 0.5]],
    )
    target = Structure.model_validate(dict(forms=[form], supports=supports, branches=[]))
    return spec, plan, target


def _run(spec: Record, plan: Record, target: Structure) -> tuple[Record, dict[str, bytes]]:
    original = deepcopy((spec, plan, target.model_dump()))
    receipts: dict[str, bytes] = {}
    task = CreativeSession(
        "离线复验", lambda _: pytest.fail("剖面修正不应请求模型"), journal=receipts.__setitem__
    )
    result = fit_sections(task, spec, plan, target)
    assert not task.calls
    assert (spec, plan, target.model_dump()) == original
    return result, receipts


def test_recut_improves_widths_without_changing_centers_tips_or_face_count() -> None:
    spec, plan, target = _fixture()
    before = measure_core(spec, plan, target)
    result, log = _run(spec, plan, target)
    assert result is not spec and before["issues"]
    after = measure_core(result, plan, target)
    assert not after["issues"] and after["identity"] == before["identity"]
    widths = [row["actual"] for row in after["forms"][0]["sections"]]
    np.testing.assert_allclose(widths, [2 / 3, 1, 2 / 3], atol=1e-4)
    first, last = (np.array(s["meshes"][0]["sections"]) for s in (spec, result))
    np.testing.assert_array_equal(first[:, :3], last[:, :3])
    np.testing.assert_array_equal(first[[0, -1]], last[[0, -1]])
    np.testing.assert_allclose(last[:, 3] / last[:, 4], first[:, 3] / first[:, 4])
    assert len(prepare_rest(spec)[1].triangles) == len(prepare_rest(result)[1].triangles)
    assert spec["objects"] == result["objects"] and spec["materials"] == result["materials"]
    receipt = json.loads(log["section-fit.json"])
    assert receipt["adopted"] and receipt["instances"] == ["core"]
    assert receipt["before"] > receipt["after"]
    assert receipt["trial"] == sha(encode(result))
    assert receipt["original"] == sha(log["section-original.json"]) == sha(encode(spec))
    # 进入误差容限后再次运行不应继续收缩。
    again, _ = _run(result, plan, target)
    assert again is result


def test_reversed_world_axis_after_rotation_and_nonuniform_scaling() -> None:
    spec, plan, target = _fixture()
    spec["objects"][0].update(rotation=[0, 0, 90], scale=[1.2, 1.5, 1.3], position=[1, 2, -0.4])
    form = target.forms[0]
    form.axis, form.size = [0, -1, 0], [3, 9.6, 1.3]
    form.sections[-1] = [0.9, 1]
    result, _ = _run(spec, plan, target)
    assert result is not spec
    source = spec["meshes"][0]["sections"]
    fixed = result["meshes"][0]["sections"]
    assert fixed[1] == source[1] and fixed[-2][3] < source[-2][3]
    assert result["objects"] == spec["objects"]
    assert not measure_core(result, plan, target)["issues"]


@pytest.mark.parametrize("protection", ["joint", "bearing"])
def test_improved_width_cannot_break_real_contact_or_support(protection: str) -> None:
    spec, plan, target = _fixture(protection)
    before = measure_core(spec, plan, target)
    trial, changed = _proposal(spec, before)
    after = measure_core(trial, plan, target)
    key = "joints" if protection == "joint" else "load"
    assert changed == ["core"] and not before[key]["issues"] and after[key]["issues"]
    result, log = _run(spec, plan, target)
    receipt = json.loads(log["section-fit.json"])
    assert receipt["after"] < receipt["before"]
    assert not receipt["adopted"] and result is spec
    assert receipt["trial"] == sha(encode(trial))


@pytest.mark.parametrize("case", ["shared", "fold", "endpoints", "compliant", "no_loft"])
def test_ambiguous_or_inapplicable_corrections_keep_source(case: str) -> None:
    spec, plan, target = _fixture()
    mesh = spec["meshes"][0]
    match case:
        case "shared":
            spec["objects"].append(
                dict(id="other", mesh="spine", material="gold", position=[0, 4, 0])
            )
        case "fold":
            mesh["sections"][2][:3] = [-3.5, 1, 0]
        case "endpoints":
            mesh["sections"] = mesh["sections"][::6]
        case "compliant":
            target.forms[0].sections = [[0.1, 1], [0.5, 1], [0.9, 1]]
        case "no_loft":
            spec["meshes"] = [dict(id="spine", type="box")]
    if case not in ("no_loft", "compliant"):
        before = measure_core(spec, plan, target)
        assert any("截面宽度偏差" in reason for reason in before["issues"])
    result, log = _run(spec, plan, target)
    assert result is spec and "section-fit.json" not in log


def test_unmeasurable_mesh_rolls_back_with_reason() -> None:
    spec, plan, target = _fixture()
    spec["meshes"][0]["sections"][3][3] = 0
    result, log = _run(spec, plan, target)
    receipt = json.loads(log["section-fit.json"])
    assert result is spec and not receipt["adopted"] and receipt["reason"]
    assert log["section-original.json"] == encode(spec)


def test_global_error_cannot_hide_damaged_part_or_missing_identity() -> None:
    spec, plan, target = _fixture()
    old = measure_core(spec, plan, target)
    old["forms"].append({"instance": "second", "sections": [{"expected": 1.0, "actual": 1.0}]})
    improved = deepcopy(old)
    for sample in improved["forms"][0]["sections"]:
        sample["actual"] = sample["expected"]
    assert _preserved(old, improved) and not _preserved(old, old)
    reduced = deepcopy(improved)
    reduced["forms"][1]["sections"][0]["actual"] = 0.9
    assert not _preserved(old, reduced)
    missing = deepcopy(improved)
    missing["identity"]["members"][0]["instances"] = []
    assert not _preserved(old, missing)
    improved["forms"].pop()
    assert not _preserved(old, improved)


@pytest.mark.parametrize("stride", [3, 6])
def test_sparse_loft_gains_real_control_stations_with_no_extra_faces(stride: int) -> None:
    spec, plan, target = _fixture()
    original = spec["meshes"][0]
    original["sections"] = original["sections"][::stride]
    original["steps"] = 8
    target.forms[0].sections = [[0.2, 0.5], [0.5, 1], [0.8, 0.5]]
    before = deepcopy(spec)
    log: dict[str, bytes] = {}
    task = CreativeSession(
        "离线首稿", lambda _: pytest.fail("禁止额外请求"), journal=log.__setitem__
    )
    assert measure_core(spec, plan, target)["issues"]
    fixed = fit_initial_sections(task, spec, plan, target)
    report = json.loads(log["section-fit.json"])
    assert not task.calls and report["initial"] and report["adopted"]
    assert fixed is not spec and spec == before
    assert not measure_core(fixed, plan, target)["issues"]
    mesh = fixed["meshes"][0]
    assert len(mesh["sections"]) > len(original["sections"])
    for index in (0, -1):
        assert mesh["sections"][index] == original["sections"][index]
    assert mesh["steps"] < original["steps"] and mesh["segments"] == original["segments"]
    assert len(prepare_rest(fixed)[1].triangles) == len(prepare_rest(spec)[1].triangles)


def test_width_and_thickness_compensation_can_improve_underfilled_transverse_axis() -> None:
    spec, plan, target = _fixture()
    for row in spec["meshes"][0]["sections"]:
        row[4] = 0.24
    before = measure_core(spec, plan, target)
    fixed, _ = _run(spec, plan, target)
    after = measure_core(fixed, plan, target)
    assert fixed["meshes"][0]["sections"][3][4] > 0.24
    assert before["forms"][0]["sizeRatio"][2] < 2 / 3
    assert not after["issues"] and after["forms"][0]["sizeRatio"][2] >= 2 / 3


@pytest.mark.parametrize("case", ["open", "normal", "off_axis", "shared", "fold"])
def test_first_attempt_avoids_uncertain_surfaces_and_full_assembly_measurement(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, plan, target = _fixture()
    mesh = spec["meshes"][0]
    if case == "open":
        mesh["caps"] = False
    elif case == "normal":
        target.forms[0].kind = "normal"
    elif case == "off_axis":
        target.forms[0].axis = [0.2, 1, 0]
    elif case == "fold":
        mesh["sections"][3][0] = -3.5
    else:
        spec["objects"].append({**spec["objects"][0], "id": "duplicate"})
    monkeypatch.setattr(
        "toolkits.studio_chat.craft_section_fit.measure_core",
        lambda *_: pytest.fail("不适用时不应重测整个场景"),
    )
    task = CreativeSession("离线首稿", lambda _: pytest.fail("禁止额外请求"))
    assert fit_initial_sections(task, spec, plan, target) is spec


def test_profile_gain_must_not_lose_existing_connection_or_worsen_proportions() -> None:
    spec, plan, target = _fixture()
    before = measure_core(spec, plan, target)
    before["joints"]["contacts"] = [dict(child="tube", end="start", parent="base", satisfied=True)]
    before["forms"][0]["sizeRatio"] = [1, 2, 1]
    better = deepcopy(before)
    for sample in better["forms"][0]["sections"]:
        sample["actual"] = sample["expected"]
    better["forms"][0]["sizeRatio"] = [1, 1.7, 1]
    assert _preserved(before, better)
    worse = deepcopy(better)
    worse["forms"][0]["sizeRatio"] = [1, 2.1, 1]
    assert not _preserved(before, worse)
    better["joints"]["contacts"][0]["satisfied"] = False
    assert not _preserved(before, better)


@pytest.mark.parametrize("sign,scale", [(1, 0.2), (-1, 4.0)])
def test_tightly_inserted_ring_cannot_pinch_an_opening_profile(sign: int, scale: float) -> None:
    # 接口向内原本张开，补环后仅靠锁定端面会造成新的局部凹陷。
    source = (
        np.array([[0, 0, 0, 1, 0.7], [0.4, 0, 0, 1.1, 0.8], [2, 0, 0, 1.3, 1], [4, 0, 0, 1, 1]])
        * scale
    )
    controls = np.insert(source, 1, _interpolate(source, 8)[0][1], axis=0)
    trial = controls.copy()
    trial[1:3, 3:] *= 0.67
    patch = {"sections": trial[::sign].tolist(), "steps": 4}
    result = _guard_transition(source[::sign], controls[::sign], patch)
    assert result is not None
    fixed = np.asarray(result["sections"])[::sign]
    curve = _interpolate(fixed, 4)[0]
    assert np.all(curve[:9, 3:] >= source[0, 3:] - 1e-9)
    np.testing.assert_array_equal(fixed[:, :3], controls[:, :3])
    np.testing.assert_array_equal(fixed[[0, -1]], controls[[0, -1]])
    np.testing.assert_array_equal(patch["sections"], trial[::sign])


def test_shared_station_cannot_violate_either_endpoint_slope() -> None:
    source = np.array([[0, 0, 0, 1, 1], [0.1, 0, 0, 1, 1], [0.3, 0, 0, 1, 1]])
    trial = source.copy()
    trial[1, 3:] = [0.5, 1.5]
    result = _guard_transition(source, source, {"sections": trial.tolist(), "steps": 3})
    assert result is not None
    np.testing.assert_allclose(result["sections"][1][3:], [0.95, 1.05])


def _lathe_fixture(protection: str = "") -> tuple[Record, Record, Structure]:
    spec, plan, target = _fixture(protection)
    profile = [[0, -2], *[[1, y] for y in (-2, -1.6, -1, 0, 1, 1.6, 2)], [0, 2]]
    spec["meshes"][0] = dict(id="spine", type="lathe", segments=16, profile=profile)
    # 局部正 Y 指向世界负 X，在世界坐标里测量时，第一站实际位于母线尾部。
    spec["objects"][0].update(rotation=[0, 0, 90], scale=[1, 2, 0.5])
    target.forms[0].sections[-1][1] = 0.9
    return spec, plan, target


@pytest.mark.parametrize("first", [True, False])
def test_lathe_cut_respects_axis_order_and_preserves_end_caps_and_face_budget(first: bool) -> None:
    spec, plan, target = _lathe_fixture()
    assert measure_core(spec, plan, target)["issues"]
    task = CreativeSession("旋转体", lambda _: pytest.fail("禁止额外请求"))
    fit = fit_initial_sections if first else fit_sections
    result = fit(task, spec, plan, target)
    assert result is not spec
    original, fixed = (np.asarray(s["meshes"][0]["profile"]) for s in (spec, result))
    np.testing.assert_array_equal(fixed[[0, 1, -2, -1]], original[[0, 1, -2, -1]])
    np.testing.assert_array_equal(fixed[:, 1], original[:, 1])
    # 位于容限内的近端不向 0.9 强行收窄，只修正另一侧的错误。
    np.testing.assert_allclose(fixed[[2, -3], 0], [1, 0.5])
    assert fixed[:, 0].max() == original[:, 0].max()
    assert result["objects"] == spec["objects"]
    assert len(prepare_rest(spec)[1].triangles) == len(prepare_rest(result)[1].triangles)
    assert not measure_core(result, plan, target)["issues"]
    assert fit(task, result, plan, target) is result


@pytest.mark.parametrize("case", ["lean", "fold", "step", "pinch", "axis", "shared", "cavity"])
def test_lathe_rejects_ambiguous_or_shared_profiles(case: str) -> None:
    spec, plan, target = _lathe_fixture()
    mesh = spec["meshes"][0]
    if case == "lean":
        mesh["lean"] = [0.05, 0]
    elif case == "fold":
        mesh["profile"][4][1] = -1.5
    elif case == "step":
        mesh["profile"][4] = [0.7, -1]
    elif case == "pinch":
        mesh["profile"][4][0] = 0
    elif case == "axis":
        target.forms[0].axis = [1, 0.1, 0]
    elif case == "shared":
        spec["objects"].append({**spec["objects"][0], "id": "second"})
    else:
        target.forms[0].cavity = "through"
    fixed, log = _run(spec, plan, target)
    assert fixed is spec and not log


@pytest.mark.parametrize("mode", ["joint", "bearing"])
def test_lathe_proposal_cannot_detach_supports(mode: str) -> None:
    spec, plan, target = _lathe_fixture(mode)
    trial, changed = _proposal(spec, measure_core(spec, plan, target))
    assert changed == ["core"] and trial is not spec
    fixed, log = _run(spec, plan, target)
    assert fixed is spec and not json.loads(log["section-fit.json"])["adopted"]


def test_local_lathe_repair_keeps_a_valid_taper_away_from_the_fault() -> None:
    spec, plan, target = _lathe_fixture()
    spec["objects"][0]["rotation"] = [0, 0, -90]
    radii = [0.08, 0.19, 0.40, 0.73, 0.9, 1, 0.95, 0.75, 0.3, 0.21, 0.18]
    profile = [[r, k * 0.4 - 2] for k, r in enumerate(radii)]
    spec["meshes"][0]["profile"] = profile
    target.forms[0].sections = [[0.1, 0.04], [0.5, 1], [0.8, 0.75], [0.9, 0.25]]
    result, _ = _run(spec, plan, target)
    fixed = result["meshes"][0]["profile"]
    assert fixed[:6] == profile[:6] and fixed[9:] == profile[9:]
    assert fixed[8][0] == pytest.approx(0.75)
    assert not measure_core(result, plan, target)["issues"]


def test_lathe_anchor_does_not_cut_a_notch_inside_a_taper() -> None:
    spec, plan, target = _lathe_fixture()
    spec["objects"][0]["rotation"] = [0, 0, -90]
    profile = [[0.1, -2], [0.45, -1.6], [0.72, -1.2], [1, 0], [0.7, 1.6], [0.3, 2]]
    spec["meshes"][0]["profile"] = profile
    target.forms[0].sections = [[0.1, 0.05], [0.2, 0.23], [0.5, 1], [0.9, 0.7]]
    result, _ = _run(spec, plan, target)
    fixed = result["meshes"][0]["profile"]
    assert fixed[0] == profile[0] and fixed[3:] == profile[3:]
    assert 0.1 < fixed[1][0] < fixed[2][0] < 1
    assert not measure_core(result, plan, target)["issues"]
