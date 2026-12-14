"""用合成结构核验世界坐标局部重建、装配依赖与失败回滚。"""

import json
from base64 import b64encode
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_multijoint import joint_report
from toolkits.studio_chat.craft_rebuild import catalogue, rebuild
from toolkits.studio_chat.craft_rebuild_scope import scope_for
from toolkits.studio_chat.craft_remodel import remodel
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import joint_gaps
from toolkits.studio_chat.scene_geometry import prepare_rest


def _hero() -> Record:
    return {
        "width": 128,
        "height": 96,
        "camera": {"eye": [0, 0, 0], "target": [0, 0, -10]},
        "materials": [{"id": "m", "color": "#227799"}, {"id": "n", "color": "#119955"}],
        "meshes": [{"id": "rebuild.0", "type": "box"}],
        "objects": [
            {
                "id": key,
                "mesh": "rebuild.0",
                "material": "m" if key in {"a", "b"} else "n",
                "position": [x, 0, -10],
            }
            for key, x in [("a", -3), ("b", 3), ("c", 0), ("d", 1)]
        ],
    }


def _plan(*pieces: Record) -> Record:
    return {"reason": "实测跨件连接问题", "pieces": list(pieces)}


def _beam() -> Record:
    return {
        "id": "c",
        "kind": "beam",
        "width": 0.25,
        "points": [{"on": "a", "near": [-2, 0.2, -10]}, {"on": "b", "near": [2, -0.1, -10]}],
    }


def test_anchor_projection_and_shared_mesh() -> None:
    """斜梁锚在三角形内部，共享旧网格的其他对象保持不动。"""
    hero = _hero()
    plan = _plan(_beam())
    result = rebuild(hero, {"c"}, plan)
    assert hero == _hero() and plan == _plan(_beam())
    assert result["meshes"][0] == hero["meshes"][0]
    for i in [0, 1, 3]:
        assert hero["objects"][i] == result["objects"][i]
    assert result["materials"] == hero["materials"]
    part = result["objects"][2]
    assert part["id"] == "c" and part["material"] == "n"
    assert part["mesh"] != "rebuild.0"
    assert part["position"] == pytest.approx([0, 0.05, -10])
    assert part["scale"][1] == pytest.approx(np.hypot(5, 0.3))
    assert max(joint_gaps(result, [("c", "a"), ("c", "b")])) < 1e-6


def test_new_surface_as_anchor() -> None:
    """同批先重建横梁，再将放样件接到新梁，禁止锚到本轮会被废弃的表面。"""
    loft = {
        "id": "d",
        "kind": "loft",
        "points": [
            {"on": "c", "near": [1.6, 0.6, -10], "radii": [0.08, 0.08]},
            [1.65, 0.85, -10, 0.12, 0.08],
            [2, 1.3, -10, 0, 0],
        ],
        "axis": [0, 0, 1],
    }
    hero = _hero()
    result = rebuild(hero, {"c", "d"}, _plan(_beam(), loft))
    assert result["objects"][3]["position"][0] > 1.5
    assert max(joint_gaps(result, [("d", "c"), ("c", "a"), ("c", "b")])) < 1e-6
    with pytest.raises(ValueError, match="尚未重建"):
        rebuild(hero, {"c", "d"}, _plan(loft, _beam()))
    assert hero == _hero()


def test_coaxial_and_ring_anchor() -> None:
    """同轴环继承真实旋转，圆心附近的锚点须落在环管而非中空部分。"""
    hero = _hero()
    hero["meshes"].append({"id": "shaft", "type": "cylinder"})
    hero["objects"][0].update(mesh="shaft", rotation=[90, 0, 0])
    ring = {"id": "c", "kind": "torus", "size": [2, 0.2, 2], "coaxial": "a", "offset": 0.25}
    tube = {
        "id": "d",
        "kind": "tube",
        "radius": 0.08,
        "points": [
            {"on": "c", "near": [-2.8, 0, -9.75]},
            [-1, 0.5, -10],
            {"on": "b", "near": [2, 0, -10]},
        ],
    }
    result = rebuild(hero, {"c", "d"}, _plan(ring, tube))
    assert result["objects"][2]["position"] == pytest.approx([-3, 0, -9.75])
    assert result["objects"][2]["rotation"] == [90, 0, 0]
    assert result["objects"][3]["position"][0] > -2.3
    assert max(joint_gaps(result, [("d", "c"), ("d", "b")])) < 1e-6
    assert catalogue(result, {"c"})["parts"][2]["axis"] == pytest.approx([0, 0, 1])


def test_rail_between_surfaces() -> None:
    """封边薄壳由两组锚点和中间轮廓共同定义。"""
    rail = {
        "id": "c",
        "kind": "rail",
        "edges": [
            [{"on": "a", "near": [-2, y, -10]} for y in [-0.3, 0.3]],
            [[0, -0.4, -9.8], [0, 0.4, -9.8]],
            [{"on": "b", "near": [2, y, -10]} for y in [-0.3, 0.3]],
        ],
        "camber": 0.12,
        "thickness": 0.02,
    }
    result = rebuild(_hero(), {"c"}, _plan(rail))
    assert result["meshes"][-1]["type"] == "patch"
    assert max(joint_gaps(result, [("c", "a"), ("c", "b")])) < 1e-6
    assert len(prepare_rest(result)[1].triangles) > 100


@pytest.mark.parametrize(
    "data",
    [
        _plan({**_beam(), "id": "b"}),
        _plan({**_beam(), "id": "missing"}),
        _plan(_beam(), _beam()),
        _plan({**_beam(), "id": ["c"]}),
        _plan({**_beam(), "material": "m"}),
        _plan({**_beam(), "orbit": None}),
        _plan({**_beam(), "width": float("nan")}),
        _plan({**_beam(), "points": [[2, 0, -10]] * 2}),
        _plan({**_beam(), "points": [[0, 0, -10], [300, 0, -10]]}),
        _plan({**_beam(), "points": [{"on": "unknown", "near": [0, 1, -10]}, [0, 0, -10]]}),
        _plan({"id": "c", "kind": "box", "at": [0, 0, -10], "size": [1, 1, 1]}),
        _plan({"id": "c", "kind": "torus", "coaxial": "a", "size": [2, 0.2, 2]}),
        _plan({"id": "c", "kind": "rail", "edges": 0}),
        _plan(_beam(), {"id": "d", "kind": "unknown"}),
    ],
)
def test_rollback(data: Record) -> None:
    """部分提案无效时不得写入任何零件。"""
    hero = _hero()
    with pytest.raises(ValueError):
        rebuild(hero, {"c", "d"}, data)
    assert hero == _hero()


def test_arrays_locked() -> None:
    """不给放射组和行列阵列独立重建许可。"""
    hero = _hero()
    hero["arrays"] = [{**hero["objects"][1], "id": "line", "count": 2, "step": [0, 1, 0]}]
    hero["objects"].append({**hero["objects"][2], "id": "c.radial.1"})
    original = deepcopy(hero)
    editable = {"c", "c.radial.1", "line", "line.0.0", "d"}
    assert catalogue(hero, editable)["editable"] == ["d"]
    for key in editable - {"d"}:
        with pytest.raises(ValueError):
            rebuild(hero, editable, _plan({**_beam(), "id": key}))
    assert hero == original


def test_world_control_points_and_private_mesh() -> None:
    """已旋转的局部控制点和半径须转换到世界坐标，私有网格编号保持不变。"""
    hero = _hero()
    hero["meshes"].append(
        {
            "id": "curve",
            "type": "loft",
            "sections": [[0.1 * i, 0, 0, 0.1, 0.05] for i in range(14)],
            "axis": [0, 1, 0],
        }
    )
    hero["objects"][2].update(mesh="curve", scale=[2, 2, 2], rotation=[0, 0, 90])
    row = catalogue(hero, {"c"})["parts"][2]
    assert len(row["outline"]) == 8
    assert row["outline"][-1] == pytest.approx([0, 2.6, -10, 0.2, 0.1])
    assert row["axis"] == pytest.approx([-1, 0, 0])
    result = rebuild(hero, {"c"}, _plan(_beam()))
    assert result["objects"][2]["mesh"] == "curve"
    assert len(result["meshes"]) == len(hero["meshes"])


def _diagram() -> Record:
    plan: Record = {
        "members": [{"id": k, "shape": "固定支座", "show": True, "joint": "free"} for k in "abcd"]
        + [
            {
                "id": "pin",
                "shape": "立柱",
                "parent": "c",
                "profile": "rod",
                "joint": "touch",
                "show": True,
            }
        ],
        "joints": [{"child": "pin", "parent": "c", "end": "start"}],
    }
    plan["identity"] = identity_report(plan, _hero())["members"]
    return plan


def _lens() -> Lens:
    return Lens.model_validate(
        {
            "title": "零件复检",
            "concept": "对接与衔接",
            "rect": [50, 50, 1100, 650],
            "silhouette": "多点组合",
            "form": "assembly",
            "motion": "rigid",
            "horizonY": 350,
            "groundY": 620,
            "fov": 45,
            "sky": "#334466",
            "horizon": "#7799aa",
            "fog": "#445566",
            "extinction": 0,
            "ambient": 0.4,
            "sun": {"direction": [1, 1, 0]},
            "bloom": 0,
            "ground": "solid",
            "floorColor": "#443322",
            "wave": 0,
            "reflection": 0,
        }
    )


def _proposal_task(log: dict[str, bytes], piece: Record, approve: bool) -> CreativeSession:
    def reply(request: Record) -> Record:
        result = _plan(piece)
        if "rebuild-proposal.png" in log:
            images = [
                x["image_url"]["url"]
                for x in request["messages"][1]["content"]
                if x.get("type") == "image_url"
            ]
            target = log["rebuild-proposal.png" if approve else "rebuild-source.png"]
            choice = "A" if images[0].endswith(b64encode(target).decode()) else "B"
            result = {
                "choice": choice,
                "reason": "核对装配接点和轮廓",
                "passed": True,
                "remaining": [],
            }
        return {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}],
        }

    return CreativeSession("装配", reply, journal=log.__setitem__, budget=13)


@pytest.mark.parametrize("mode", ["approve", "decline", "wrong_end", "wrong_shape", "floating"])
def test_new_geometry_requires_proof_and_vote(mode: str) -> None:
    """同名新件须经过实体、指定端面、形态、能见度、审图五重核对，原件及原绑定不被覆盖。"""
    scene = _hero()
    diagram = _diagram()
    original = deepcopy(diagram)
    log: dict[str, bytes] = {}
    piece: Record = {
        "id": "pin",
        "kind": "beam",
        "width": 0.23,
        "points": [[0, 0.5, -10], [0, 1.9, -10]],
    }
    if mode == "wrong_end":
        piece["points"].reverse()
    elif mode == "wrong_shape":
        piece = {"id": "pin", "kind": "sphere", "at": [0, 1, -10], "size": [1, 1, 1]}
    elif mode == "floating":
        piece["points"] = [[0, 1.55, -10], [0, 1.9, -10]]
    task = _proposal_task(log, piece, mode == "approve")
    result = remodel(task, _lens(), diagram, scene, [])
    audit = json.loads(log["rebuild-audit.json"])
    assert scene == _hero()
    assert diagram["identity"][:-1] == original["identity"][:-1]
    if mode == "approve":
        assert audit["changed"] and audit["added"] == ["pin"]
        assert audit["candidate"]["proof"]["joints"][0]["gap"] < 1e-6
        assert diagram["identity"][-1] == {"id": "pin", "status": "direct", "instances": ["pin"]}
        assert len(result["objects"]) == len(scene["objects"]) + 1
        assert result["objects"][-1]["material"] == scene["objects"][2]["material"]
        assert audit["selectedSHA256"] != audit["originalSHA256"]
    else:
        assert result is scene and diagram == original
        assert audit["selectedSHA256"] == audit["originalSHA256"]
        if mode != "decline":
            assert len(audit["rejected"]) == 2 and "rebuild-proposal.png" not in log


@pytest.mark.parametrize(
    "state",
    [
        "conflict",
        "merged",
        "removed",
        "array",
        "many",
        "unknown",
        "claimed",
        "contained",
        "duplicated",
    ],
)
def test_ambiguous_missing_never_gets_permission(state: str) -> None:
    plan = _diagram()
    if state == "many":
        plan["members"][-1]["count"] = 2
    elif state == "unknown":
        plan["members"][-1].pop("profile")
    elif state == "claimed":
        plan["identity"][0].update(status="alias", instances=["pin"])
    elif state == "contained":
        plan["identity"][0].update(status="merged", instances=[], containedIn="pin")
    elif state == "duplicated":
        plan["identity"].append(deepcopy(plan["identity"][-1]))
    else:
        plan["identity"][-1]["status"] = state
    scene = _hero()
    scope = scope_for(
        plan,
        scene,
        identity_report(plan, scene),
        {"issues": [], "hidden": []},
        joint_report(plan, scene),
    )
    assert not scope.missing
    with pytest.raises(ValueError):
        scope.validate(_plan({"id": "pin"}))


def test_only_connected_changes_and_redundant_world_hints() -> None:
    plan = _diagram()
    plan["members"][0].update(joint="touch", parent="b")
    plan["members"][1].update(joint="touch", parent="c")
    scene = _hero()
    scope = scope_for(
        plan,
        scene,
        identity_report(plan, scene),
        {"issues": [], "hidden": ["a"]},
        joint_report(plan, scene),
    )
    assert scope.validate(_plan(*[{"id": k} for k in "abc"]))[0] == list("abc")
    for ids in [
        ["a", "c"],
        ["a", "b", "d"],
        ["a", "pin"],
        ["b"],
        ["a", "a"],
        ["a", "b", "c", "d", "pin"],
    ]:
        with pytest.raises(ValueError):
            scope.validate(_plan(*[{"id": k} for k in ids]))
    hinted = {**_beam(), "at": [0, 0, -10], "rotation": [0, 0, 0]}
    assert rebuild(scene, {"c"}, _plan(hinted)) == rebuild(scene, {"c"}, _plan(_beam()))
    with pytest.raises(ValueError):
        rebuild(scene, {"c"}, _plan({**hinted, "rotation": [0, 90, 0]}))


def test_failed_audit_write_cannot_commit_binding() -> None:
    """审图同意但审计写入失败，也不允许先提交缺件绑定。"""
    scene = _hero()
    diagram = _diagram()
    log: dict[str, bytes] = {}
    task = _proposal_task(
        log,
        {"id": "pin", "kind": "beam", "width": 0.23, "points": [[0, 0.5, -10], [0, 1.9, -10]]},
        True,
    )

    def write(name: str, raw: bytes) -> None:
        if name == "rebuild-audit.json":
            raise OSError("模拟审计介质不可写")
        log[name] = raw

    task.journal = write
    with pytest.raises(OSError, match="模拟审计"):
        remodel(task, _lens(), diagram, scene, [])
    assert json.loads(log["rebuild-review-decision.json"])["changed"]
    assert scene == _hero() and diagram == _diagram()


def test_existing_endpoint_cannot_be_traded_for_midspan_contact() -> None:
    """重建后仍有表面接触，但原有首端反转成为末端时，须按附加端面约束退回。"""
    initial: Record = {
        "id": "pin",
        "kind": "beam",
        "width": 0.23,
        "points": [[0, 0.5, -10], [0, 1.9, -10]],
    }
    scene = _hero()
    scene["objects"].append({**scene["objects"][0], "id": "pin"})
    scene = rebuild(scene, {"pin"}, _plan(initial))
    diagram = _diagram()
    diagram["identity"][-1].update(status="direct", instances=["pin"])
    previous = deepcopy(diagram)
    log: dict[str, bytes] = {}
    task = _proposal_task(log, {**initial, "points": [[0, 1.8, -10], [0, 0.5, -10]]}, True)
    assert remodel(task, _lens(), diagram, scene, [{"remaining": ["检查受力端"]}]) is scene
    report = json.loads(log["rebuild-audit.json"])
    assert report["contactsBefore"]["contacts"][0]["satisfied"]
    assert not report["rejected"][0]["contacts"]["contacts"][0]["satisfied"]
    assert "rebuild-proposal.png" not in log and diagram == previous
