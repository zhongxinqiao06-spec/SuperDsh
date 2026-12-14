"""敞口壳体、真实三角形裁剪、静态装配及失败回滚。无网络或领域特定样本。"""

import json
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_sculpt import sculpt, sculpture
from toolkits.studio_chat.craft_shell_fit import fit_shells, shell_report
from toolkits.studio_chat.craft_shell_mesh import compile_shells, vessel_component
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import Scene, prepare_rest


def _target() -> Structure:
    return Structure.model_validate(
        {
            "forms": [
                {
                    "id": "unit",
                    "axis": [0, 1, 0],
                    "kind": "long",
                    "size": [2, 4, 1.6],
                    "sections": [[0.15, 0.8], [0.4, 1], [0.7, 0.34], [0.85, 0.82]],
                    "cavity": "open",
                }
            ],
            "branches": [],
            "supports": [],
        }
    )


def _part(**changes: object) -> Record:
    return {
        "id": "unit",
        "kind": "vessel",
        "at": [600, 350, 0],
        "material": "ink",
        "ends": [0.65, 0.8],
        "wall": 0.1,
        "bottom": 0.12,
        "segments": 24,
        **changes,
    }


def _scene(**params: object) -> tuple[Record, Record, Structure]:
    goals = _target()
    raw = compile_shells({"pieces": [_part(**params)]}, goals)["pieces"][0]
    spec = vessel_component(raw, [0, 0, 0], 1)
    spec.update(
        width=240,
        height=140,
        materials=[{"id": "ink", "color": "#145026"}],
        camera={"eye": [0, 3, 7], "target": [0, 0, 0], "fov": 48},
    )
    return (
        spec,
        {"members": [{"id": "unit", "profile": "vessel", "joint": "free", "tier": "core"}]},
        goals,
    )


def _box(
    spec: Record,
    plan: Record,
    key: str,
    position: list[float],
    size: list[float],
    parent: str = "unit",
) -> None:
    spec["meshes"].append({"type": "box", "id": key})
    spec["objects"].append(
        {"id": key, "material": "ink", "position": position, "mesh": key, "scale": size}
    )
    plan["members"].append(
        {"id": key, "parent": parent, "joint": "insert" if parent == "unit" else "touch"}
    )


def _task() -> CreativeSession:
    return CreativeSession("装配", lambda _: pytest.fail("不得发起模型请求"))


@pytest.mark.parametrize("offset", [[0, 0], [0.95, -0.8]])
def test_closed_material_open_mouth_normals_and_dimensions(offset: list[float]) -> None:
    spec, plan, goals = _scene(offset=offset)
    scene, g = prepare_rest(spec)
    report = shell_report(spec, plan, goals)
    assert not report["issues"]
    vessel = report["vessels"][0]
    assert vessel["closed"] and vessel["faces"] == 124 * 24
    assert 0 < vessel["neckInradius"] < vessel["rimInradius"]
    assert 0 < vessel["wallDistanceLowerBound"] <= vessel["minRadialWall"]
    assert vessel["bottomThickness"] == pytest.approx(0.48)
    assert vessel["depth"] == pytest.approx(3.52)
    xyz = g.triangles.reshape(-1, 3)
    assert np.ptp(xyz, axis=0) == pytest.approx(goals.forms[0].size, abs=1e-6)
    assert np.allclose(xyz.max(axis=0) + xyz.min(axis=0), 0, atol=1e-6)
    assert np.allclose(np.linalg.norm(g.normals, axis=2), 1, atol=1e-6)
    assert ("lean" in scene.meshes[0].model_dump()) == any(offset)
    cap = g.triangles[(g.triangles[:, :, 1] == 2).all(axis=1)]
    assert len(cap) == 48
    # 口沿内圈没有覆盖中心的三角扇。
    assert (
        np.min(np.linalg.norm(cap[:, :, (0, 2)] - cap[:, :, (0, 2)].mean(axis=(0, 1)), axis=2))
        > 0.2
    )
    if not any(offset):
        assert vessel["minRadialWall"] == pytest.approx(0.08 * np.cos(np.pi / 24))


def test_odd_polygon_and_short_transition_preserve_envelope_and_refine() -> None:
    spec, plan, goals = _scene(offset=[0.46, 0.62], segments=11)
    _, geom = prepare_rest(spec)
    assert np.ptp(geom.triangles.reshape(-1, 3), axis=0) == pytest.approx(goals.forms[0].size)
    assert not shell_report(spec, plan, goals)["issues"]
    goals.forms[0].sections = [[0.1, 0.5], [0.5, 1], [0.52, 0.25], [0.9, 0.4]]
    raw = compile_shells({"pieces": [_part()]}, goals)["pieces"][0]
    profile = vessel_component(raw, [0, 0, 0], 1)["meshes"][0]["profile"]
    assert len([p for p in profile[:32] if 0 < p[1] < 0.02]) >= 2


def test_submerged_edge_hits_neck_despite_valid_endpoints_and_mouth() -> None:
    spec, plan, goals = _scene()
    _box(spec, plan, "bar", [0.43, 1.25, 0], [0.1, 2.5, 0.1])
    before = deepcopy(spec)
    bad = shell_report(spec, plan, goals)
    assert "穿壁" in "".join(bad["issues"])
    assert bad["vessels"][0]["inserts"][0]["minLocalMargin"] < 0
    result = fit_shells(_task(), spec, plan, goals)
    assert spec == before and result is not spec
    assert not shell_report(result, plan, goals)["issues"]
    assert result["objects"][1]["position"][0] < 0.24
    assert fit_shells(_task(), result, plan, goals) is result


def test_final_gate_rechecks_moved_parts_and_does_not_accept_invalid_revisions() -> None:
    spec, plan, goals = _scene(offset=[0.8, -0.3])
    _box(spec, plan, "stem", [0.8, 1, 0], [0.08, 3, 0.08])
    assert measure_core(spec, plan, goals)["shell"]["issues"]
    result = fit_shells(_task(), spec, plan, goals)
    assert not measure_core(result, plan, goals)["issues"]
    result["objects"][1]["position"][2] += 0.91
    assert "穿壁" in "".join(measure_core(result, plan, goals)["issues"])


def test_rigid_descendants_crossing_lip_and_canted_shell() -> None:
    spec, plan, goals = _scene(offset=[0.28, -0.18])
    _box(spec, plan, "stem", [1.25, 0.1, 0], [0.08, 4.2, 0.08])
    _box(spec, plan, "cap", [1.25, 1.95, 0], [0.9, 0.34, 0.72], "stem")
    assert shell_report(spec, plan, goals)["issues"]
    result = fit_shells(_task(), spec, plan, goals)
    assert not shell_report(result, plan, goals)["issues"]
    shifts = np.subtract(
        [r["position"] for r in result["objects"]], [r["position"] for r in spec["objects"]]
    )
    assert np.allclose(shifts[0], 0) and np.allclose(shifts[1], shifts[2])
    assert shifts[1, 0] < 0 and shifts[1, 1] > 0
    assert result["meshes"] == spec["meshes"]


def test_airborne_insert_and_frozen_identity() -> None:
    spec, plan, goals = _scene()
    _box(spec, plan, "key", [0, 5, 0], [0.08, 1.2, 0.08])
    plan["identity"] = [
        {"id": "unit", "instances": ["unit"], "status": "direct"},
        {"id": "key", "instances": ["new"], "status": "alias"},
    ]
    spec["objects"][1]["id"] = "new"
    result = fit_shells(_task(), spec, plan, goals)
    checked = shell_report(result, plan, goals)
    assert not checked["issues"] and checked["vessels"][0]["inserts"][0]["id"] == "new"
    spec["objects"].pop()
    assert shell_report(spec, plan, goals)["issues"]


def test_wide_or_external_locked_group_does_not_change() -> None:
    spec, plan, goals = _scene()
    _box(spec, plan, "key", [2, 2, 0], [2.5, 2, 2.5])
    before = deepcopy(spec)
    assert fit_shells(_task(), spec, plan, goals) is spec and before == spec
    spec["objects"][1]["scale"] = [0.08, 2, 0.08]
    plan["joints"] = [{"child": "key", "parent": "unit"}]
    assert fit_shells(_task(), spec, plan, goals) is spec
    assert shell_report(spec, plan, goals)["issues"]


def test_three_outside_instances_do_not_collapse_to_the_same_solution() -> None:
    spec, plan, goals = _scene()
    for key in ("a", "b", "c"):
        _box(spec, plan, key, [0.89, 1, 0], [0.06, 3, 0.06])
    result = fit_shells(_task(), spec, plan, goals)
    assert not shell_report(result, plan, goals)["issues"]
    assert len({tuple(row["position"]) for row in result["objects"]}) == 4


def test_coincident_inserts_and_repeated_instances() -> None:
    spec, plan, goals = _scene()
    for key in ("a", "b"):
        _box(spec, plan, key, [0, 1, 0], [0.06, 3, 0.06])
    assert "分离" in "".join(shell_report(spec, plan, goals)["issues"])
    result = fit_shells(_task(), spec, plan, goals)
    assert not shell_report(result, plan, goals)["issues"]
    spec["objects"].pop()
    plan["members"].pop()
    plan["members"][-1]["count"] = 2
    spec["arrays"] = [
        {**spec["objects"].pop(), "position": [1.2, 1, 0], "count": 2, "step": [0.12, 0, 0]}
    ]
    result = fit_shells(_task(), spec, plan, goals)
    assert "arrays" in result and len(result["objects"]) == 1
    checked = shell_report(result, plan, goals)
    assert not checked["issues"]
    assert [r["id"] for r in checked["vessels"][0]["inserts"]] == ["a.0.0", "a.0.1"]


@pytest.mark.parametrize("defect", ["overlap", "open_floor", "flat", "rotation"])
def test_invalid_delivered_profile_is_rejected(defect: str) -> None:
    spec, plan, goals = _scene()
    profile = spec["meshes"][0]["profile"]
    if defect == "overlap":
        profile[39][0] = 1.2
    elif defect == "open_floor":
        profile[-1][0] = 0.03
    elif defect == "flat":
        profile[-1][1] = profile[-2][1] = -0.5
    else:
        spec["objects"][0]["rotation"] = [45, 0, 0]
    assert shell_report(spec, plan, goals)["issues"]


def test_limit_design_variables_and_require_matching_goal() -> None:
    with pytest.raises(ValueError, match="闭合"):
        _scene(wall=0.38)
    for unknown in (
        {"kind": "lathe"},
        {"size": [3, 4, 5]},
        {"offset": [1.05, 0]},
        {"segments": True},
    ):
        with pytest.raises(ValueError):
            _scene(**unknown)
    assert shell_report({}, {}, _target().model_copy(update={"forms": []})) == {
        "issues": [],
        "vessels": [],
    }


def test_programmatic_compilation_from_single_bounded_reply() -> None:
    lens = Lens.model_validate(
        dict(
            title="验证",
            concept="组合件",
            rect=[400, 100, 800, 600],
            silhouette="空腔",
            form="assembly",
            motion="rigid",
            horizonY=199,
            groundY=620,
            fov=47,
            sky="#202330",
            horizon="#344455",
            fog="#668899",
            extinction=0,
            ambient=0.4,
            sun={"direction": [1, 1, 0]},
            bloom=0,
            ground="solid",
            floorColor="#474747",
            wave=0,
            reflection=0,
        )
    )
    goals = _target()
    goals.forms[0].size = [170, 340, 130]
    payload = {
        "materials": [{"id": "ink", "color": "#228899"}],
        "pieces": [_part(offset=[0.2, 0.1])],
    }

    def send(request: Record) -> Record:
        assert "vessel" in request["messages"][0]["content"]
        return {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(payload)}}],
        }

    session = CreativeSession("组合件", send)
    scene, data = sculpt(session, lens, targets=goals)
    assert session.calls == 1
    assert Scene.model_validate(scene) == Scene.model_validate(sculpture(lens, data))
    assert not shell_report(scene, {"members": [{"id": "unit", "joint": "free"}]}, goals)["issues"]
