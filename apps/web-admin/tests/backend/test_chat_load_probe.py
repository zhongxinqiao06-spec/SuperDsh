"""仅用合成网格验证分叉、接触带和承重分布，覆盖错误装配与阵列。"""

import json
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_load_probe import probe_load
from toolkits.studio_chat.creative_session import Record


def _part(
    key: str, x: float, y: float, scale: list[float], mesh: str = "box", **options: object
) -> Record:
    return dict(id=key, mesh=mesh, material="ink", position=[x, y, 0], scale=scale, **options)


def _scene(*objects: Record) -> Record:
    return dict(
        width=240,
        height=140,
        camera=dict(eye=[0, 1, 8], target=[0, 0, 0]),
        materials=[dict(id="ink", color="#604831")],
        meshes=[
            dict(type="box", id="box"),
            dict(type="cylinder", id="post", segments=16),
            dict(type="tube", id="curve", path=[[0, 0, 0], [0.9, 0.1, 0], [2, 0.3, 0]], radius=0.1),
            dict(type="torus", id="ring", tube=0.06, segments=12),
            dict(type="sphere", id="shell", segments=16),
        ],
        objects=list(objects),
    )


def _branch(scene: Record, ids: list[str], count: int = 2) -> Record:
    original = deepcopy(scene)
    result = probe_load(
        scene, {"root": ["hub"], "limbs": ids}, [dict(root="root", arms=["limbs"], count=count)], []
    )
    assert original == scene
    json.dumps(result, allow_nan=False)
    return result


def _arms() -> Record:
    return _scene(
        _part("hub", 0, 0, [1, 1, 1]),
        _part("left", -1.3, 0, [2, 0.16, 0.16]),
        _part("right", 1.3, 0, [2, 0.16, 0.16]),
    )


def test_boxes_can_attach_at_either_end_and_slightly_enter_the_root() -> None:
    report = _branch(_arms(), ["right", "left"])
    assert report["issues"] == []
    row = report["branches"][0]
    assert row["minAngle"] == pytest.approx(180)
    assert row["arms"][1]["direction"] == pytest.approx([-1, 0, 0])


@pytest.mark.parametrize("ids", [["fork"], ["fork", "fork.radial.1", "fork.radial.2"]])
def test_shared_curved_mesh_fans_out_without_counting_the_first_instance_twice(
    ids: list[str],
) -> None:
    scene = _scene(_part("hub", 0, 0, [0.65, 0.65, 0.65], "shell"))
    for i in range(3):
        key = "fork" if i == 0 else f"fork.radial.{i}"
        scene["objects"].append(_part(key, 0, 0, [1, 1, 1], "curve", rotation=[0, 0, i * 120]))
    result = _branch(scene, ids, 3)
    assert not result["issues"]
    assert result["branches"][0]["minAngle"] == pytest.approx(120, abs=0.001)


@pytest.mark.parametrize("x", [0, 3])
def test_midspan_intersection_and_floating_arm_are_not_attachment(x: float) -> None:
    scene = _arms()
    scene["objects"][1].update(position=[x, 0, 0], scale=[4, 0.16, 0.16])
    result = _branch(scene, ["left", "right"])
    assert any("left" in r and "根端" in r for r in result["issues"])


@pytest.mark.parametrize(
    ("order", "axis", "ok"),
    [("left right", "x", True), ("right left", "x", False), ("left right", "z", False)],
)
def test_opposed_arms_must_obey_signed_order(order: str, axis: str, ok: bool) -> None:
    request = {"root": "hub", "arms": order.split(), "count": 2, "opposedAxis": axis}
    result = probe_load(_arms(), {k: [k] for k in ("hub", "left", "right")}, [request], [])
    assert (not result["issues"]) == ok


def test_identical_directions_and_reused_ids_are_not_two_branches() -> None:
    scene = _arms()
    scene["objects"][1]["position"] = [1.3, 0, 0]
    trace = _branch(scene, ["left", "right"])
    assert any("left" in r and "right" in r and "重合" in r for r in trace["issues"])
    assert _branch(scene, ["right", "right"])["issues"]
    assert _branch(scene, ["left"], 3)["issues"]
    assert _branch(scene, ["hub", "left"])["issues"]
    assert _branch(scene, ["left", "missing"])["issues"]


def _supports(scene: Record, ids: list[str]) -> Record:
    original = deepcopy(scene)
    result = probe_load(
        scene, {"top": ["plate"], "stands": ids}, [], [dict(load="top", bases=["stands"])]
    )
    json.dumps(result, allow_nan=False)
    assert scene == original
    return result


def _top() -> Record:
    return _part("plate", 0, 0, [5, 1, 2])


def test_array_and_individual_supports_have_equivalent_contact_hulls() -> None:
    scene = _scene(_top())
    scene["arrays"] = [_part("legs", -1, -1, [0.4, 1, 0.5], "post", count=2, step=[2, 0, 0])]
    result = _supports(scene, ["legs"])
    assert not result["issues"]
    item = result["supports"][0]["loads"][0]
    assert item["margin"] == pytest.approx(0.25, abs=1e-5)
    assert len(item["contacts"]) == 2
    explicit = _supports(scene, ["legs.0.0", "legs.0.1"])
    assert explicit == result


def test_two_bases_one_side_do_not_balance_and_duplicate_bases_are_flagged() -> None:
    scene = _scene(_top(), _part("u", -1, -1, [0.4, 1, 0.5]), _part("v", -2, -1, [0.4, 1, 0.5]))
    result = _supports(scene, ["u", "v"])
    assert result["supports"][0]["loads"][0]["margin"] < 0
    assert any("plate" in r and "偏出" in r for r in result["issues"])
    scene["objects"][1]["position"] = scene["objects"][2]["position"] = [0, -1, 0]
    overlap = _supports(scene, ["u", "v"])
    assert any("u" in r and "v" in r and "重合" in r for r in overlap["issues"])


@pytest.mark.parametrize("x,y", [(0, 1), (0, -1.2), (3, -1), (0, -0.7)])
def test_above_gap_edge_or_deep_penetration_fail_even_with_a_valid_second_base(
    x: float, y: float
) -> None:
    scene = _scene(_top(), _part("valid", 0, -1, [0.6, 1, 0.6]), _part("bad", x, y, [1, 1, 1]))
    result = _supports(scene, ["valid", "bad"])
    assert any("bad" in r for r in result["issues"])
    assert not any("valid" in r for r in result["issues"])


def test_empty_center_of_annular_base_does_not_support_a_small_load() -> None:
    scene = _scene(_part("plate", 0, 0, [0.5, 1, 0.5]), _part("rim", 0, -0.56, [4, 1, 4], "ring"))
    result = _supports(scene, ["rim"])
    assert any("rim" in r and "未贴合" in r for r in result["issues"])


def test_rotated_crossed_beams_have_a_real_contact_polygon_without_vertex_containment() -> None:
    scene = _scene(
        _part("plate", 0, 0, [4, 1, 0.6]), _part("foot", 0, -1, [4, 1, 0.5], rotation=[0, 60, 0])
    )
    result = _supports(scene, ["foot"])
    assert result["issues"] == []
    row = result["supports"][0]["loads"][0]
    assert np.allclose(row["areaCenter"], [0, 0, 0])
    assert row["margin"] == pytest.approx(0.25, abs=1e-5)


def test_separate_loads_cannot_borrow_another_instances_support() -> None:
    scene = _scene(
        _part("first", 0, 0, [1, 1, 1]),
        _part("second", 4, 0, [1, 1, 1]),
        _part("leg", 0, -1, [1, 1, 1]),
    )
    result = probe_load(
        scene,
        {"pair": ["first", "second"], "support": ["leg"]},
        [],
        [dict(load="pair", bases=["support"])],
    )
    assert any("second" in r for r in result["issues"])
    assert not any("first" in r for r in result["issues"])


def test_missing_members_and_extra_aliases_fail_without_accessing_unknown_objects() -> None:
    scene = _scene(_top())
    result = probe_load(
        scene,
        {"top": ["plate"]},
        [dict(root="lost", arms=["top"], count=2)],
        [dict(load="top", bases=["unmapped"])],
    )
    assert any("lost" in s for s in result["issues"])
    assert any("unmapped" in s for s in result["issues"])
    assert not probe_load(scene, {}, [], [])["issues"]
