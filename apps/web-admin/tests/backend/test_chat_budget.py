"""用合成网格的实际三角面核对预算、实例配额和保留原稿的边界。"""

import json
from collections import Counter
from copy import deepcopy

import pytest
from pydantic import ValidationError

from toolkits.studio_chat.craft_budget import allocate, inventory, refine_budget
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_plan import Blueprint, blueprint
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import joint_gaps
from toolkits.studio_chat.scene_geometry import prepare_rest


def _lens() -> Lens:
    return Lens.model_validate(
        dict(
            title="构件预算",
            concept="分层装配",
            rect=[140, 120, 1050, 600],
            silhouette="连续弧线与附属件",
            form="assembly",
            motion="rigid",
            horizonY=350,
            groundY=610,
            fov=45,
            sky="#111222",
            horizon="#557799",
            fog="#445566",
            extinction=0,
            ambient=0.3,
            sun={"direction": [1, 1, 0]},
            bloom=0,
            ground="solid",
            floorColor="#554433",
            wave=0,
            reflection=0,
        )
    )


def _piece(key: str, x: float = 0) -> Record:
    return {"id": key, "mesh": "shared", "position": [x, 0, 0], "material": "ink"}


def _scene(*objects: Record) -> Record:
    return {
        "camera": {"eye": [0, 0, 8], "target": [0, 0, 0]},
        "width": 192,
        "height": 112,
        "materials": [{"id": "ink", "color": "#778899"}],
        "meshes": [{"id": "shared", "type": "sphere", "segments": 12}],
        "objects": list(objects),
    }


def _part(key: str, tier: str, faces: int) -> Record:
    return {"id": key, "tier": tier, "faces": faces, "shape": "有厚度的实体"}


def _plan(*parts: Record) -> Record:
    return Blueprint.model_validate(
        {"proportions": "以核心件为主", "members": list(parts)}
    ).model_dump()


def _counts(spec: Record) -> dict[str, int]:
    scene, geometry = prepare_rest(spec)
    counts = Counter(geometry.owner.tolist())
    return {obj.id: counts[index] for index, obj in enumerate(scene.objects)}


def _forbid_model(_: Record) -> Record:
    raise AssertionError("分配网格预算不得请求模型")


def test_shared_template_and_rectangular_array_use_distinct_total_budgets() -> None:
    """整组配额只能消费一次，未绑定实例不随同网格的核心件加密。"""
    spec = _scene(_piece("shell"), _piece("spare", 3))
    spec["meshes"].append({"id": "budget.0", "type": "box"})
    spec["arrays"] = [
        {**_piece("nodes", -2), "count": 2, "rows": 2, "step": [1, 0, 0], "rowStep": [0, 1, 0]}
    ]
    plan = _plan(
        _part("shell", "core", 960),
        {**_part("nodes", "detail", 192), "count": 4},
        _part("absent", "support", 100),
    )
    original, frozen = deepcopy(spec), deepcopy(plan)
    improved = allocate(plan, spec)
    assert spec == original and plan == frozen
    assert improved == allocate(plan, spec)
    assert len(improved["objects"]) == 2 and len(improved["arrays"]) == 1
    for group in ("objects", "arrays"):
        for old, new in zip(spec[group], improved[group], strict=True):
            assert {**new, "mesh": old["mesh"]} == old
    assert improved["materials"] == spec["materials"]
    assert _counts(improved) == {
        "shell": 960,
        "spare": 120,
        **{f"nodes.{r}.{c}": 48 for r in range(2) for c in range(2)},
    }
    report = inventory(plan, improved)
    assert report["byTier"] == {"core": 960, "detail": 192, "unbound": 120}
    assert [row["actual"] for row in report["members"]] == [960, 192, 0]
    assert report["total"] == sum(_counts(improved).values())


def test_split_alias_and_radial_instances_receive_single_group_quota() -> None:
    spec = _scene(
        _piece("one"),
        _piece("two", 1),
        _piece("turn", 2),
        _piece("turn.radial.1", 3),
        _piece("outer", 4),
    )
    plan = _plan(
        _part("body", "core", 448), _part("turn", "support", 240), _part("skin", "detail", 48)
    )
    plan["identity"] = [
        {"id": "body", "status": "split", "instances": ["one", "two"]},
        {"id": "turn", "status": "array", "instances": ["turn", "turn.radial.1"]},
        {"id": "skin", "status": "alias", "instances": ["outer"]},
    ]
    result = allocate(plan, spec)
    assert _counts(result) == {
        "one": 224,
        "two": 224,
        "turn": 120,
        "turn.radial.1": 120,
        "outer": 48,
    }
    assert result["objects"][2]["mesh"] == result["objects"][3]["mesh"]
    assert [r["actual"] for r in inventory(plan, result)["members"]] == [448, 240, 48]


def test_overbooked_allocations_protect_core_and_count_expanded_instances() -> None:
    """模型目标可超过总限额，实际三角面须含每个展开实例且按层级分配。"""
    spec = _scene()
    keys = ["detail", "support", "core"]
    spec["arrays"] = [
        {**_piece(k, 2 * i), "count": 4, "step": [0, 1, 0]} for i, k in enumerate(keys)
    ]
    plan = _plan(*[_part(k, k, 18500) for k in keys])
    result = allocate(plan, spec)
    report = inventory(plan, result)
    actual = report["byTier"]
    assert actual["core"] > actual["support"] > actual["detail"] >= 4 * 48
    assert report["total"] == sum(_counts(result).values()) <= 18500
    assert actual["core"] == 4 * 3968
    assert all(r["requested"] == 18500 for r in report["members"])


def test_core_never_degrades_and_impossible_floor_is_rejected_atomically() -> None:
    spec = _scene()
    spec["meshes"][0]["segments"] = 64
    spec["arrays"] = [{**_piece("main"), "count": 4, "step": [1, 0, 0]}]
    plan = _plan(_part("main", "core", 4))
    assert _counts(allocate(plan, spec)) == _counts(spec)
    spec["arrays"][0]["count"] = 5
    original = deepcopy(spec)
    with pytest.raises(ValueError, match="超出"):
        allocate(plan, spec)
    assert spec == original


@pytest.mark.parametrize(
    ("shape", "target"),
    [
        (
            {
                "type": "patch",
                "grid": [[[x, y, 0] for x in range(3)] for y in range(3)],
                "steps": 3,
            },
            98,
        ),
        (
            {
                "type": "patch",
                "grid": [[[x, y, 0] for x in range(3)] for y in range(3)],
                "steps": 3,
                "thickness": 0.1,
            },
            252,
        ),
        (
            {
                "type": "tube",
                "path": [[0, 0, 0], [1, 0.1, 0], [2, 0, 0]],
                "radius": 0.1,
                "steps": 2,
                "segments": 8,
                "caps": False,
            },
            256,
        ),
        (
            {
                "type": "loft",
                "sections": [[0, 0, 0, 0.2, 0.3], [1, 0, 0, 0.3, 0.2], [2, 0, 0, 0.3, 0.3]],
                "roundStart": True,
                "roundEnd": True,
                "steps": 4,
                "segments": 8,
            },
            992,
        ),
        ({"type": "torus", "segments": 8}, 256),
        ({"type": "lathe", "segments": 8, "profile": [[0, 0], [1, 1], [0, 2]]}, 48),
        ({"type": "cone", "segments": 8}, 48),
        ({"type": "cylinder", "segments": 8}, 96),
    ],
)
def test_discrete_levels_include_caps_poles_and_rims(shape: Record, target: int) -> None:
    """端盖、尖极点、封边、开放截面和圆头都应按编译后的实际面数分配。"""
    spec = _scene(_piece("main"))
    spec["meshes"] = [{"id": "shared", **shape}]
    plan = _plan(_part("main", "core", target))
    result = allocate(plan, spec)
    assert _counts(spec)["main"] < target
    assert _counts(result)["main"] == target
    assert inventory(plan, result)["total"] == target
    for field, value in shape.items():
        if field not in {"steps", "segments"}:
            assert result["meshes"][0][field] == value


def test_template_ceiling_does_not_resize_unassigned_instances() -> None:
    """网格槽位耗尽时拒绝分离或跳过分配，不能把未绑定实例一起加密。"""
    spec = _scene(_piece("main"), _piece("other", 1))
    spec["meshes"].extend({"id": f"frame.{i}", "type": "box"} for i in range(47))
    plan = _plan(_part("main", "core", 960))
    log: dict[str, bytes] = {}
    task = CreativeSession("检查共享模板", _forbid_model, journal=log.__setitem__)
    result = refine_budget(task, _lens(), plan, spec)
    assert _counts(result)["other"] == _counts(spec)["other"]


def test_legacy_and_animated_inputs_are_not_retessellated() -> None:
    spec = _scene(_piece("part"))
    old = _plan({"id": "part", "shape": "旧版构件"})
    assert old["joints"] == []
    assert allocate(old, spec) is spec
    assert inventory(old, spec)["byTier"] == {"unbound": 120}
    spec["motions"] = [{"type": "rigid", "objects": ["part"], "period": 2, "angle": 12}]
    plan = _plan(_part("part", "core", 500))
    assert allocate(plan, spec) is spec
    log: dict[str, bytes] = {}
    task = CreativeSession("预算", _forbid_model, journal=log.__setitem__)
    assert refine_budget(task, _lens(), plan, spec) is spec
    record = json.loads(log["face-budget.json"])
    assert not record["changed"] and record["before"] == record["after"]


def test_budget_protects_measured_contact_and_retries_only_core() -> None:
    """球面采样变为奇数后负轴不再经过接点，应放弃支撑件简化，保留核心加密。"""
    spec = _scene(_piece("main"), {**_piece("leg", 1), "mesh": "other"})
    spec["meshes"].append({"id": "other", "type": "sphere", "segments": 16})
    plan = _plan(
        _part("main", "core", 224),
        {**_part("leg", "support", 130), "parent": "main", "joint": "touch"},
    )
    pair = [("leg", "main")]
    assert joint_gaps(spec, pair)[0] < 1e-6
    assert joint_gaps(allocate(plan, spec), pair)[0] > 0.01
    log: dict[str, bytes] = {}
    task = CreativeSession("检查接点", _forbid_model, journal=log.__setitem__)
    result = refine_budget(task, _lens(), plan, spec)
    record = json.loads(log["face-budget.json"])
    assert [r["mode"] for r in record["trials"]] == ["all", "core"]
    assert record["trials"][0]["blockers"] and not record["trials"][1]["blockers"]
    assert _counts(result) == {"main": 224, "leg": 224} and joint_gaps(result, pair)[0] < 1e-6
    assert record["changed"] and record["limit"] == 18500 and task.calls == 0


def test_nested_refinement_keeps_meridians_and_respects_budget() -> None:
    spec = _scene(_piece("core"))
    plan = _plan(_part("core", "core", 450))
    result = allocate(plan, spec, nested=True)
    assert result["meshes"][0]["segments"] == 24
    assert inventory(plan, result)["total"] == 528
    assert spec["meshes"][0]["segments"] == 12


def test_noop_fallback_preserves_rejection_reason() -> None:
    spec = _scene(_piece("main"), {**_piece("leg", 1), "mesh": "other"})
    spec["meshes"].append({"id": "other", "type": "sphere", "segments": 16})
    plan = _plan(
        _part("main", "core", 120),
        {**_part("leg", "support", 130), "parent": "main", "joint": "touch"},
    )
    log: dict[str, bytes] = {}
    task = CreativeSession("无需加密核心", _forbid_model, journal=log.__setitem__)
    assert refine_budget(task, _lens(), plan, spec) is spec
    report = json.loads(log["face-budget.json"])
    assert report["trials"][0]["blockers"] and report["blockers"]


@pytest.mark.parametrize(
    "bad", [{"faces": 3}, {"faces": 18501}, {"faces": True}, {"faces": 4.5}, {"tier": "hero"}]
)
def test_plan_rejects_invalid_mesh_budget(bad: Record) -> None:
    with pytest.raises(ValidationError):
        _plan({**_part("main", "core", 300), **bad})


@pytest.mark.parametrize(
    "bad", [{"parent": "unknown"}, {"via": "leg"}, {"end": "middle"}, {"via": "main"}]
)
def test_joint_plan_requires_known_distinct_parts_and_valid_ends(bad: Record) -> None:
    plan = _plan(_part("main", "core", 300), _part("leg", "support", 40))
    plan["joints"] = [{"child": "leg", "parent": "main", "end": "start", **bad}]
    with pytest.raises(ValidationError):
        Blueprint.model_validate(plan)


def test_new_blueprint_requires_complete_face_targets_with_at_least_one_core() -> None:
    """旧计划可以读取。新生成时，缺少单件配额或核心优先级都必须由模型重提。"""
    responses = iter(
        [
            [_part("base", "core", 512), {"id": "edge", "shape": "细节"}],
            [_part("base", "support", 512), _part("edge", "detail", 36)],
            [_part("base", "core", 512), _part("edge", "detail", 36)],
        ]
    )

    def send(_: Record) -> Record:
        payload = {"proportions": "实物装配", "members": next(responses), "joints": []}
        return {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(payload)}}],
        }

    log: dict[str, bytes] = {}
    task = CreativeSession("设计面数预算", send, journal=log.__setitem__)
    plan = blueprint(task, _lens())
    assert task.calls == 3
    assert [m["tier"] for m in plan["members"]] == ["core", "detail"]
    assert [m["faces"] for m in plan["members"]] == [512, 36]
    assert all(f"assembly-plan-{n}-invalid.json" in log for n in (1, 2))
