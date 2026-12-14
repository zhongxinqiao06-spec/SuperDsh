"""合成装配验证真实表面、重复节距、身份和审图否决，测试不访问外部服务。"""

import json
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_constraints import _branch, solve_structure
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_meridian import conform_rods
from toolkits.studio_chat.craft_plan import Blueprint
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import joint_gaps
from toolkits.studio_chat.scene_geometry import _rotation


def _object(key: str, x: float, y: float, mesh: str = "block", **values: object) -> Record:
    return dict(id=key, mesh=mesh, material="ink", position=[x, y, 0], **values)


def _frame() -> Record:
    return dict(
        width=240,
        height=140,
        camera={"eye": [0, 2, 12], "target": [0, 0, 0]},
        materials=[{"id": "ink", "color": "#d38e32"}],
        meshes=[{"id": "block", "type": "box"}],
        objects=[_object("platform", 0, 0, scale=[5, 1, 1])],
        arrays=[_object("pin", -1, 1.05, count=3, step=[1, 0.04, 0], scale=[0.3, 1, 0.3])],
    )


def _solve(scene: Record, *members: Record) -> tuple[Record, Record]:
    def fail(_: Record) -> Record:
        raise AssertionError("静态约束求解不得调用模型")

    lens = Lens.model_validate(
        dict(
            title="零件",
            concept="装配",
            rect=[100, 80, 1100, 620],
            silhouette="测试",
            form="assembly",
            motion="rigid",
            horizonY=350,
            groundY=620,
            fov=45,
            sky="#111111",
            horizon="#111111",
            fog="#111111",
            extinction=0,
            ambient=0.3,
            sun={"direction": [1, 1, 0]},
            bloom=0,
            ground="solid",
            floorColor="#aaaaaa",
            wave=0,
            reflection=0,
        )
    )
    log: dict[str, bytes] = {}
    task = CreativeSession("装配", fail, journal=log.__setitem__)
    notes = [{"shape": "测试件", "joint": "touch", **item} for item in members]
    notes[0]["joint"] = "free"
    plan = Blueprint.model_validate({"proportions": "合成", "members": notes}).model_dump()
    plan["identity"] = identity_report(plan, scene)["members"]
    original = deepcopy(scene)
    out = solve_structure(task, lens, plan, scene)
    assert original == scene
    assert identity_report(plan, out)["members"] == plan["identity"]
    return out, json.loads(log["constraint-fit.json"])


def test_projection_solves_all_members_preserving_pitch_and_offset() -> None:
    scene = _frame()
    out, log = _solve(scene, {"id": "platform"}, {"id": "pin", "parent": "platform", "count": 3})
    assert log["changed"] and min(log["before"]) > 0.04 and max(log["after"]) < 1e-5
    assert out["arrays"][0]["step"] == scene["arrays"][0]["step"]
    assert out["objects"] == scene["objects"]
    assert out["arrays"][0]["position"][1] == pytest.approx(0.92, abs=0.001)
    result, second = _solve(
        out, {"id": "platform"}, {"id": "pin", "parent": "platform", "count": 3}
    )
    assert result is out and not second["changed"]


def test_descendants_move_together_without_breaking_array() -> None:
    scene = _frame()
    scene["objects"].append(_object("foot", 0, -1.2, scale=[5, 1, 1]))
    scene["arrays"][0].update(position=[-1, 1, 0], step=[1, 0, 0])
    out, log = _solve(
        scene,
        {"id": "foot"},
        {"id": "platform", "parent": "foot"},
        {"id": "pin", "parent": "platform", "count": 3},
    )
    assert len(log["attempts"][0]["carried"]) == 4
    assert out["arrays"][0]["position"][1] - out["objects"][0]["position"][1] == pytest.approx(1)
    assert max(log["after"]) < 1e-5


def test_constrained_rail_extension_keeps_far_end_and_other_mesh_users() -> None:
    scene = _frame()
    scene["meshes"].append(
        {"id": "rail", "type": "tube", "radius": 0.1, "path": [[-2, 0, 0], [0, 0, 0], [2, 0, 0]]}
    )
    scene["objects"] = [_object("support", 0, 0, "rail"), _object("other", 0, -2, "rail")]
    scene["arrays"] = [_object("tie", 0, 0.17, count=3, step=[1.25, 0, 0], scale=[0.3, 0.3, 0.3])]
    out, log = _solve(scene, {"id": "support"}, {"id": "tie", "parent": "support", "count": 3})
    assert log["attempts"][0]["method"] == "extend"
    assert max(log["after"]) < 1e-5
    assert out["meshes"][1] == scene["meshes"][1]
    assert out["objects"][1]["mesh"] == "rail"
    edited = next(m for m in out["meshes"] if m["id"] == out["objects"][0]["mesh"])
    assert edited["path"][:-1] == scene["meshes"][1]["path"][:-1]
    assert edited["path"][-1][0] > 2.3
    assert out["arrays"] == scene["arrays"]


def _radial() -> Record:
    scene = _frame()
    scene["arrays"] = []
    scene["meshes"] += [
        dict(id="skin", type="lathe", profile=[[0, -0.5], [1, -0.4], [2, 0]]),
        dict(id="strip", type="tube", path=[[0, 0, 0], [1, 0, 0], [2, 0, 0]], radius=0.06),
    ]
    scene["objects"] = [_object("shell", 0, 0, "skin", rotation=[13, 0, 0])]
    for i in range(4):
        scene["objects"].append(
            _object("bar" if not i else f"bar.radial.{i}", 0, 0.6, "strip", rotation=[0, i * 90, 0])
        )
    return scene


def _beads() -> Record:
    scene = _frame()
    scene["arrays"] = []
    scene["meshes"] = [
        dict(id="rim", type="torus", tube=0.08, segments=27),
        dict(id="bead", type="sphere"),
    ]
    scene["objects"] = [_object("ring", 0, 0, "rim", scale=[4, 2, 4], rotation=[67, 12, 13])]
    for i, angle in enumerate(np.arange(6) * np.pi / 3):
        scene["objects"].append(
            _object(
                "unit" if i == 0 else f"unit.radial.{i}",
                float(np.cos(angle)),
                float(np.sin(angle)),
                "bead",
                scale=[0.2] * 3,
            )
        )
    return scene


def test_full_polar_pattern_seats_on_tilted_ring() -> None:
    scene = _beads()
    out, log = _solve(scene, {"id": "ring"}, {"id": "unit", "parent": "ring", "count": 6})
    assert log["changed"] and log["attempts"][0]["method"] == "radial"
    assert max(joint_gaps(out, log["links"])) < 1e-5
    points = np.array([m["position"] for m in out["objects"][1:]])
    local = points @ _rotation([67, 12, 13])
    assert np.allclose(local[:, 1], 0, atol=1e-5)
    assert np.all(np.linalg.norm(local, axis=1) > 2.3)
    assert out["objects"][0] == scene["objects"][0]


def test_missing_or_collinear_members_do_not_imply_a_ring() -> None:
    scene = _beads()
    for i, row in enumerate(scene["objects"][1:]):
        row["position"] = [float(i), 0, 0]
    out, log = _solve(scene, {"id": "ring"}, {"id": "unit", "parent": "ring", "count": 6})
    assert not log["changed"] and out == scene
    assert "直线" in log["attempts"][0]["radialSkipped"]


def test_meridians_match_bent_surface_with_shared_mesh_and_axis() -> None:
    scene = _radial()
    out, log = _solve(
        scene, {"id": "shell"}, {"id": "bar", "parent": "shell", "profile": "rod", "count": 4}
    )
    assert log["attempts"][0]["method"] == "meridian"
    assert max(joint_gaps(out, log["links"])) < 1e-5
    assert len(out["meshes"]) == len(scene["meshes"])
    assert np.allclose(out["meshes"][-1]["path"], np.array([[0, -0.5, 0], [1, -0.4, 0], [2, 0, 0]]))
    for item in out["objects"][1:]:
        assert np.allclose(_rotation(item["rotation"])[:, 1], _rotation([13, 0, 0])[:, 1])


def test_general_guards_partial_cycles_and_unrelated_mesh_users() -> None:
    scene = _radial()
    group = [(item["id"], "shell") for item in scene["objects"][1:]]
    with pytest.raises(ValueError, match="一部分"):
        _branch(scene, group, group[:-1])
    with pytest.raises(ValueError, match="回路"):
        _branch(scene, [*group, ("shell", "bar")], group)
    scene["objects"].append(_object("separate", 0, 2, "strip"))
    with pytest.raises(ValueError, match="其他零件"):
        conform_rods(scene, group, {})


def test_clearance_and_infeasible_distance_reject_changes() -> None:
    scene = _frame()
    scene["objects"].append(_object("cap", 0, -1.2, scale=[5, 1, 1]))
    scene["objects"].append(_object("lock", 0, -1.1, scale=[5, 1, 1]))
    out, log = _solve(
        scene,
        {"id": "cap"},
        {"id": "platform", "parent": "cap"},
        {"id": "lock", "parent": "platform", "joint": "clearance"},
    )
    assert out is scene and not log["changed"]
    scene["arrays"][0]["position"] = [-1, 20, 0]
    out, log = _solve(scene, {"id": "platform"}, {"id": "pin", "parent": "platform", "count": 3})
    assert out is scene and not log["changed"] and log["attempts"][0]["reason"]


def test_motion_and_non_touch_groups_are_locked() -> None:
    scene = _frame()
    scene["motions"] = [
        dict(type="rigid", objects=["pin"], period=4, angle=15, axis=[0, 0, 1], pivot=[0, 0, 0])
    ]
    out, log = _solve(scene, {"id": "platform"}, {"id": "pin", "parent": "platform", "count": 3})
    assert out is scene and log["motionLocked"] and not log["attempts"]
    scene["motions"] = []
    out, log = _solve(
        scene,
        {"id": "platform"},
        {"id": "pin", "parent": "platform", "count": 3, "joint": "clearance"},
    )
    assert out is scene and not log["links"] and not log["attempts"]


def test_grid_keeps_pitch_in_both_directions_on_inclined_anchor() -> None:
    scene = _frame()
    rotation = [-16.0, 9.0, 35.0]
    axes = _rotation(rotation)
    scene["objects"][0].update(rotation=rotation, scale=[5, 1, 3])
    scene["arrays"][0].update(
        rotation=rotation,
        rows=2,
        position=(axes @ np.array([-1, 1.05, -0.5])).tolist(),
        step=axes[:, 0].tolist(),
        rowStep=axes[:, 2].tolist(),
    )
    out, log = _solve(scene, {"id": "platform"}, {"id": "pin", "parent": "platform", "count": 6})
    assert len(log["before"]) == 6 and min(log["before"]) > 0.04
    assert max(log["after"]) < 1e-5
    for key in ("step", "rowStep", "rotation", "count", "rows"):
        assert out["arrays"][0][key] == scene["arrays"][0][key]
