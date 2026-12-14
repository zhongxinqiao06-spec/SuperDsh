"""离线校验局部重建与环境委托，使用真实小场景做轨道、网格和漫游复测。"""

from copy import deepcopy

import pytest

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.world_builder import (
    Blueprint,
    Reconstruction,
    build_checked,
    connected_parts,
    resolve_axes,
    sketch_bounds,
)
from toolkits.studio_chat.world_camera import Motion
from toolkits.studio_chat.world_direction import Stage, stage
from toolkits.studio_chat.world_plan import WorldPlan
from toolkits.studio_chat.world_set import SetPlan, apply_set
from toolkits.studio_chat.world_surgery import Edit


@pytest.fixture(scope="module")
def scene() -> Stage:
    proto: Record = {"design": "展示台", "size": [2, 2, 2], "base": [0, 0, 0], "color": "#986444"}
    plan = WorldPlan.model_validate(
        {
            "title": "转台",
            "action": "缓移",
            "concept": "局部形体校核",
            "ambient": 0.32,
            "horizon": "#654321",
            "background": "#123456",
            "light": {"direction": [1, 1, 0]},
            "effects": {},
            "cameras": [{"eye": [x, 4, 12], "target": [0, 1, 0]} for x in [0, 5, -5, 1]],
            "slots": [
                {**proto, "id": "actor", "detail": True},
                {**proto, "id": "stand", "base": [-3, 0, -1]},
                {
                    **proto,
                    "id": "standCap",
                    "base": [-3, 0, -1],
                    "on": "stand",
                    "size": [2, 0.25, 2],
                },
                {**proto, "id": "wall", "detail": True, "base": [3, 0, -2], "size": [2, 5, 0.5]},
                {**proto, "id": "glow", "hologram": True, "base": [3, 0, -5]},
            ],
        }
    )
    return stage(plan, [], Motion(type="rigid", travel=[0.2, 0.0, 0.0]))


def _model() -> Record:
    return {
        "materials": [{"id": "skin", "color": "#00ffff", "metallic": 0.35}],
        "parts": [
            {"kind": "box", "id": "body", "size": [2, 2, 2], "mat": "skin"},
            {
                "kind": "box",
                "id": "tip",
                "center": [1.4, 0, 0],
                "size": [0.5, 0.5, 0.5],
                "mat": "skin",
            },
        ],
        "links": [{"parent": "body", "child": "tip"}],
    }


def _rules(**fields: object) -> SetPlan:
    return SetPlan.model_validate({"rules": [], "reason": "调光", **fields})


@pytest.fixture(scope="module")
def model(scene: Stage) -> Reconstruction:
    return build_checked(scene, _model())


def _tip() -> Record:
    return {
        "id": "tip",
        "kind": "loft",
        "axis": "x",
        "mat": "skin",
        "sections": [[1.4, 0, 0, 0.2, 0.25], [1.8, 0.01, 0, 0.1, 0.15], [2, 0.2, 0, 0, 0]],
    }


def test_resolve_axes_only_replaces_degenerate_directions() -> None:
    data = [_tip(), {**_tip(), "id": "stable", "axis": "y"}, _model()["parts"][0]]
    original = deepcopy(data)
    resolved, changes = resolve_axes(data)
    assert changes == [{"id": "tip", "declared": "x", "resolved": "z"}]
    assert resolved == [{**_tip(), "axis": "z"}, *data[1:]] and data == original
    assert resolve_axes(resolved) == (resolved, [])


@pytest.mark.parametrize(
    "sections",
    [
        [],
        [[1, 0, 0, 1, 1]],
        [[0, 0, 0], [1, 0, 0]],
        [[0, 0, 0, 1, 1], [0, 0, 0, 2, 2]],
        [[0, 0, 0, 1, 1], [float("nan"), 0, 0, 1, 1]],
    ],
)
def test_resolve_axes_cannot_invent_missing_or_degenerate_path(sections: list[list[float]]) -> None:
    with pytest.raises(ValueError):
        resolve_axes([{**_tip(), "sections": sections}])


def test_connected_parts_accepts_out_of_order_bridge_and_rejects_islands() -> None:
    draft = Blueprint.model_validate(
        {
            "parts": [{"id": k} for k in ("a", "b", "tie", "cap")],
            "materials": [{"id": "m"}],
            "links": [
                {"parent": "b", "child": "cap", "kind": "follow"},
                {"parent": "a", "child": "tie", "kind": "bridge", "to": "b"},
            ],
        }
    )
    connected_parts(draft)
    draft.links[1]["to"] = "missing"
    with pytest.raises(ValueError, match="不存在"):
        connected_parts(draft)
    draft.links.pop()
    with pytest.raises(ValueError, match="tie"):
        connected_parts(draft)
    draft.parts.append({"id": "a"})
    with pytest.raises(ValueError, match="唯一"):
        connected_parts(draft)


def test_sketch_measures_profile_offset_and_expanded_object_budget() -> None:
    data = _model()
    data["parts"] = [
        {
            "id": "rim",
            "mat": "skin",
            "kind": "lathe",
            "center": [3, 1, 0],
            "profile": [[0, 2], [1, 2], [1, 3], [0, 3]],
            "mirror": "x",
        }
    ]
    params: Record = {"size": [4, 4, 2], "objects": 2, "prefix": "kit"}
    bounds = sketch_bounds(data, params)
    assert bounds["粗网格总尺寸"] == [8, 1, 2]
    assert bounds["自动适配倍率XYZ"] == [0.5, 4, 1]
    assert bounds["零件id与实际最小XYZ最大XYZ"] == [
        ["kit.rim", [2, 3, -1], [4, 4, 1]],
        ["kit.rim.mirror", [-4, 3, -1], [-2, 4, 1]],
    ]
    assert "预算" in sketch_bounds(data, {**params, "objects": 1})["请修正草稿"]


def test_merge_replaces_whole_rows_and_rechecks_contact_and_motion(model: Reconstruction) -> None:
    snapshot = deepcopy(model)
    coat = {"id": "skin", "color": "#660066"}
    link = {"parent": "body", "child": "tip"}
    patch = Edit.model_validate(
        {"reason": "补足曲面", "parts": [_tip()], "materials": [coat], "links": [link]}
    )
    merged = patch.merge(model)
    assert merged == {
        "parts": [model.solved["parts"][0], _tip()],
        "materials": [coat],
        "links": [link],
    }
    rebuilt = build_checked(model.scene, merged)
    assert rebuilt.proof["axes"] == [{"id": "tip", "declared": "x", "resolved": "z"}]
    assert rebuilt.proof["before"][0]["gap"] > 0
    assert rebuilt.proof["after"][0]["gap"] <= rebuilt.proof["tolerance"]
    assert rebuilt.scene.ids == model.scene.ids == ["actor.body", "actor.tip"]
    assert rebuilt.scene.spec["motions"] == model.scene.spec["motions"]
    assert rebuilt.scene.shots == model.scene.shots and model == snapshot


def test_removed_children_drop_their_links_but_orphan_parents_are_rejected(
    model: Reconstruction,
) -> None:
    edit = Edit(reason="移除冗余", remove=["tip"])
    data = edit.merge(model)
    assert data["links"] == []
    rebuilt = build_checked(model.scene, data)
    assert rebuilt.scene.ids == ["actor.body"]
    assert rebuilt.scene.spec["motions"][0]["objects"] == rebuilt.scene.ids
    with pytest.raises(ValueError, match="不存在"):
        build_checked(model.scene, Edit(reason="删基件", remove=["body"]).merge(model))
    with pytest.raises(ValueError, match="links"):
        build_checked(model.scene, {**_model(), "links": []})


@pytest.mark.parametrize(
    "fields",
    [
        {"remove": ["missing"]},
        {"remove": ["tip", "tip"]},
        {"remove": ["tip"], "parts": [_tip()]},
        {"remove": ["tip"], "links": [{"child": "tip", "parent": "body"}]},
        {"parts": [_tip(), _tip()]},
        {"materials": [{"id": "a"}] * 2},
        {"links": [{"child": "tip"}] * 2},
        {"camera": {}},
    ],
)
def test_edit_rejects_conflicts_and_nonlocal_fields(model: Reconstruction, fields: Record) -> None:
    with pytest.raises(ValueError):
        Edit.model_validate({"reason": "测试冲突", **fields}).merge(model)


@pytest.mark.parametrize(
    "remove,targets",
    [
        (["actor"], []),
        (["stand"], []),
        (["wall"], []),
        (["glow"], []),
        (["missing"], []),
        (["standCap", "standCap"], []),
        (["standCap"], ["standCap"]),
        ([], ["actor"]),
        ([], ["glow"]),
        ([], ["missing"]),
        ([], ["wall", "wall"]),
    ],
)
def test_environment_cannot_bypass_ownership_and_supports(
    scene: Stage, remove: list[str], targets: list[str]
) -> None:
    plan = _rules(remove=remove, rules=[{"id": k, "style": "trim"} for k in targets])
    with pytest.raises(ValueError):
        plan.verify(scene)
    with pytest.raises(ValueError):
        apply_set(scene, plan)


def test_environment_keeps_shared_resources_and_syncs_lights(scene: Stage) -> None:
    original = deepcopy(scene)
    plan = _rules(
        remove=["standCap"],
        rules=[{"id": "wall", "style": "scatter"}],
        ambient=0.0,
        light={"direction": [0.5, 1, 0.5], "shadows": True},
        pointLights=[{"position": [3, 2, 3], "radius": 6, "intensity": 7, "color": "#ffeeaa"}],
        background="#231140",
        horizon="#000033",
    )
    result, audit = apply_set(scene, plan)
    assert scene == original and result.ids == scene.ids
    # 原始运动轨道中的可选字段也要原样保留。
    initial: Record = scene.spec
    assert result.shots == scene.shots and result.spec["motions"] == initial["motions"]
    assert result.cameras() == scene.cameras()
    assert audit["removed"] == ["standCap"] and audit["rules"][0]["materials"] == 1
    assert result.spec["objects"] == [o for o in initial["objects"] if o["id"] != "standCap.proxy"]
    assert [s.id for s in result.plan.slots] == ["actor", "stand", "wall", "glow"]
    assert result.spec["meshes"] == initial["meshes"]
    materials = {m["id"]: m for m in result.spec["materials"]}
    assert "standCap.paint" not in materials and "surface" in materials["wall.paint"]
    for m in initial["materials"]:
        if m["id"] in {"actor.paint", "stand.paint", "glow.paint"}:
            assert m == materials[m["id"]]
    for key in ("ambient", "background", "light", "horizon"):
        assert result.spec[key] == result.plan.model_dump()[key] == plan.model_dump()[key]
    assert (
        result.spec["effects"]["pointLights"]
        == result.plan.effects.model_dump()["pointLights"]
        == plan.model_dump()["pointLights"]
    )
    cleared, _ = apply_set(result, _rules(pointLights=[]))
    assert cleared.spec["effects"]["pointLights"] == [] and result.spec["effects"]["pointLights"]


def test_environment_rejects_lost_coverage_behind_the_camera(scene: Stage) -> None:
    data = scene.plan.model_dump()
    # 此面在主机位背后，删掉不会遮挡主体，却会使转身时的空方向增多。
    data["slots"].append(
        {
            "id": "rear",
            "base": [0, 0, 21],
            "design": "背景板",
            "color": "#512388",
            "size": [11, 10, 6],
        }
    )
    full = stage(WorldPlan.model_validate(data), [], Motion(type="rigid", travel=[0.2, 0.0, 0.0]))
    plan = _rules(remove=["rear"])
    plan.verify(full)
    assert full.evidence["metrics"]["emptyViews"] < scene.evidence["metrics"]["emptyViews"]
    with pytest.raises(ValueError, match="退化"):
        apply_set(full, plan)
