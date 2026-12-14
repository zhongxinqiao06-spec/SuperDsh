"""合成装配体的局部返修、旋转阵列和跨实体保护，不读取生产配置或请求模型。"""

from copy import deepcopy
from typing import cast

import numpy as np
import pytest

from toolkits.studio_chat.candidate import _patch_scene
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_finish import Coat, coat
from toolkits.studio_chat.craft_local import Surgery, operate
from toolkits.studio_chat.craft_pattern import Orbit, repeat_radial
from toolkits.studio_chat.craft_sculpt import sculpture
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import validate_scene
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest


def _lens() -> Lens:
    return Lens.model_validate(
        dict(
            title="合成钢架",
            concept="带罩支架",
            rect=[200, 180, 980, 480],
            silhouette="一对共用截面的构件",
            form="assembly",
            motion="rigid",
            horizonY=350,
            groundY=600,
            fov=48,
            sky="#8899aa",
            horizon="#acbcde",
            fog="#768590",
            extinction=0.3,
            ambient=0.4,
            bloom=0.2,
            sun={"direction": [1, 1, 1], "shadows": False},
            ground="solid",
            floorColor="#445566",
            wave=0,
            reflection=0,
        )
    )


def _assembly() -> Record:
    # 两个完全相同的局部曲线分别置于不同高度，可核对几何复用后的独立返修。
    bars = [
        {
            "kind": "tube",
            "id": name,
            "material": "metal",
            "points": [[350, y, 0], [850, y, 0]],
            "radius": 8,
        }
        for y, name in ((270, "first"), (430, "second"))
    ]
    return {
        "materials": [
            {"id": "metal", "color": "#d19823"},
            {"id": "cover", "color": "#ccddee"},
            {"id": "floor", "color": "#556677"},
        ],
        "pieces": [
            *bars,
            {
                "kind": "box",
                "id": "visor",
                "material": "cover",
                "at": [600, 350, 20],
                "size": [320, 160, 6],
            },
        ],
    }


def _plan(*edits: tuple[str, Record]) -> Surgery:
    return Surgery.model_validate(
        {
            "diagnosis": "局部曲率和支架连接偏差",
            "edits": [{"id": i, "set": fields} for i, fields in edits],
        }
    )


def test_operate_detaches_shared_mesh_without_reframing_any_other_object() -> None:
    lens = _lens()
    raw = _assembly()
    hero = sculpture(lens, raw)
    before = deepcopy((raw, hero))
    assert hero["objects"][0]["mesh"] == hero["objects"][1]["mesh"]
    change = _plan(("first", {"points": [[350, 270, 0], [600, 200, 30], [850, 270, 0]]}))
    revised = operate(lens, raw, hero, change)
    assert before == (raw, hero)
    assert revised["objects"][1:] == hero["objects"][1:]
    assert revised["objects"][0]["mesh"] != hero["objects"][0]["mesh"]
    assert revised["objects"][0]["position"] == hero["objects"][0]["position"]
    for key in ("materials", "camera", "effects", "light", "ambient", "background"):
        assert revised[key] == hero[key]
    _, a = prepare_rest(hero)
    _, b = prepare_rest(revised)
    np.testing.assert_array_equal(a.triangles[a.owner != 0], b.triangles[b.owner != 0])
    assert np.sum(a.owner == 0) < np.sum(b.owner == 0)


def test_local_shift_preserves_fitted_group_scale_and_reference_coordinates() -> None:
    lens = _lens()
    raw = _assembly()
    hero = sculpture(lens, raw)
    revised = operate(lens, raw, hero, _plan(("visor", {"at": [664, 350, 20]})))
    original = hero["objects"][-1]
    shifted = revised["objects"][-1]
    # 移动量是装配体原始屏幕宽度的五分之一；返修时不可重新缩放整组。
    delta = np.asarray(shifted["position"]) - original["position"]
    np.testing.assert_allclose(delta, [original["scale"][0] * 0.2, 0, 0], atol=2e-6)
    assert original["mesh"] == shifted["mesh"] and revised["objects"][:-1] == hero["objects"][:-1]
    assert raw["pieces"][-1]["at"] == [600, 350, 20]


def test_patch_surgery_only_changes_requested_control_net() -> None:
    lens = _lens()
    raw = _assembly()
    grid = [[[450 + i * 150, 260 + j * 90, 20] for i in range(3)] for j in range(3)]
    raw["pieces"][-1] = {
        "id": "visor",
        "kind": "patch",
        "grid": grid,
        "thickness": 2,
        "material": "cover",
    }
    hero = sculpture(lens, raw)
    changed = deepcopy(grid)
    changed[1][1][2] = 58
    candidate = operate(lens, raw, hero, _plan(("visor", {"grid": changed})))
    before = next(m for m in hero["meshes"] if m["type"] == "patch")
    after = next(m for m in candidate["meshes"] if m["type"] == "patch")
    delta = np.linalg.norm(np.subtract(after["grid"], before["grid"]), axis=-1)
    assert np.count_nonzero(delta) == 1 and delta[1, 1] > 0
    assert before["thickness"] == after["thickness"]
    assert hero["objects"][:-1] == candidate["objects"][:-1] and grid[1][1][2] == 20


@pytest.mark.parametrize(
    "edits",
    [
        [("absent", {"radius": 3})],
        [("first", {"id": "second"})],
        [("first", {"material": "floor"})],
        [("first", {"radius": 3}), ("first", {"radius": 5})],
        [("first", {"radius": 8})],
        [("first", {"radius": -1})],
    ],
)
def test_local_edits_reject_invalid_targets_and_noop(edits: list[tuple[str, Record]]) -> None:
    lens = _lens()
    raw = _assembly()
    hero = sculpture(lens, raw)
    before = deepcopy(hero)
    with pytest.raises(ValueError):
        operate(lens, raw, hero, _plan(*edits))
    assert hero == before


@pytest.mark.parametrize(
    "arrangement",
    [
        {"orbit": {"center": [600, 350, 0], "axis": "z", "count": 4}},
        {"count": 2, "step": [15, 0, 0]},
    ],
)
def test_local_edits_cannot_split_repeating_piece(arrangement: Record) -> None:
    lens = _lens()
    raw = _assembly()
    raw["pieces"][-1].update(arrangement)
    hero = sculpture(lens, raw)
    with pytest.raises(ValueError, match="阵列"):
        operate(lens, raw, hero, _plan(("visor", {"size": [30, 40, 6]})))


@pytest.mark.parametrize("axis", ["x", "y", "z"])
@pytest.mark.parametrize("rotation", [[19.0, 23.0, 37.0], [35.0, 90.0, -15.0], [0.0, -90.0, 33.0]])
def test_radial_instances_rotate_preoriented_vectors_about_world_pivot(
    axis: str, rotation: list[float]
) -> None:
    pivot = [-3.25, 1.5, 2.0]
    base = {
        "id": "leaf",
        "mesh": "sheet",
        "position": [3.5, 1.0, 4.25],
        "rotation": rotation,
        "material": "leaf",
    }
    old = deepcopy(base)
    pattern = Orbit.model_validate({"axis": axis, "count": 8, "center": [610, 251, 0]})
    result = repeat_radial({"objects": [base]}, pattern, pivot)
    assert base == old and len({o["id"] for o in result["objects"]}) == 8
    for i, item in enumerate(result["objects"]):
        angle = [0.0, 0.0, 0.0]
        angle["xyz".index(axis)] = i * 45.0
        spin = _rotation(angle)
        expected = np.array(pivot) + spin @ (np.array(base["position"]) - pivot)
        np.testing.assert_allclose(item["position"], expected, atol=1e-6)
        np.testing.assert_allclose(
            _rotation(item["rotation"]), spin @ _rotation(rotation), atol=1e-6
        )
        assert item["mesh"] == base["mesh"]


def test_radial_integral_coordinates_retain_fractional_rotation() -> None:
    component = {"objects": [{"id": "bar", "position": [3, 2, 1]}]}
    result = repeat_radial(component, Orbit(axis="z", count=8, center=[0, 0, 0]), [1, 2, 1])
    np.testing.assert_allclose(
        result["objects"][1]["position"], [1 + np.sqrt(2), 2 + np.sqrt(2), 1]
    )


def _spec() -> Record:
    scene = sculpture(_lens(), _assembly())
    scene["effects"]["hologram"] = ["metal", "floor"]
    return validate_scene(scene)


def _coat(materials: list[Record], tags: list[str]) -> Coat:
    return Coat(reason="补足通透层", materials=materials, hologram=tags)


def test_coat_touches_only_exclusive_surfaces_and_preserves_other_holograms() -> None:
    spec = _spec()
    before = deepcopy(spec)
    updated = coat(spec, {"first", "visor"}, _coat([{"id": "cover", "opacity": 0.22}], ["cover"]))
    assert spec == before and updated["effects"]["hologram"] == ["metal", "floor", "cover"]
    expected = deepcopy(spec)
    expected["materials"][1]["opacity"] = 0.22
    expected["effects"]["hologram"].append("cover")
    assert updated == expected


@pytest.mark.parametrize(
    "materials,tags",
    [
        ([{"id": "metal", "opacity": 0.4}], []),
        ([{"id": "floor", "emission": 1}], []),
        ([{"id": "unknown", "emission": 1}], []),
        ([{"id": "cover", "opacity": 0.4}, {"id": "cover", "gain": 1.5}], []),
        ([{"id": "cover", "file": "image.png"}], []),
        ([{"id": "cover", "opacity": 0}], []),
        ([], ["metal"]),
        ([], ["floor"]),
        ([], []),
    ],
)
def test_coat_guards_shared_materials_and_unknown_fields(
    materials: list[Record], tags: list[str]
) -> None:
    spec = _spec()
    before = deepcopy(spec)
    with pytest.raises(ValueError):
        coat(spec, {"first", "visor"}, _coat(materials, tags))
    assert before == spec


def test_patch_scene_locks_shared_mesh_material_and_instance_but_not_independent_objects() -> None:
    spec = _spec()
    original = deepcopy(spec)
    mesh = spec["objects"][0]["mesh"]
    assert mesh == spec["objects"][1]["mesh"]
    control = {
        "target": "mesh:" + mesh,
        "set": {"path": [[0.0, 0.0, 0.0], [1.0, 1.0, 0.0], [2.0, 0.0, 0.0]]},
    }
    forbidden: list[Record] = [
        control,
        {"target": "material:metal", "set": {"opacity": 0.3}},
        {"target": "object:second", "set": {"position": [0.0, 0.0, 0.0]}},
    ]
    for change in forbidden:
        with pytest.raises(ValueError, match="保护"):
            _patch_scene(spec, [change], {"second"})
    free = _patch_scene(spec, [control], set())
    assert cast(list[dict], free["meshes"])[0]["path"] == control["set"]["path"]
    edited = _patch_scene(
        spec, [{"target": "object:visor", "set": {"position": [0.0, 1.0, 3.0]}}], {"second"}
    )
    assert cast(list[dict], edited["objects"])[2]["position"] == [0.0, 1.0, 3.0]
    assert spec == original


@pytest.mark.parametrize(
    "fields", [{"id": "other"}, {"type": "box"}, {"segments": 32}, {"file": "x"}]
)
def test_mesh_patch_only_edits_declared_control_parameters(fields: dict[str, object]) -> None:
    spec = _spec()
    with pytest.raises(ValueError):
        _patch_scene(spec, [{"target": "mesh:" + spec["objects"][0]["mesh"], "set": fields}], set())
