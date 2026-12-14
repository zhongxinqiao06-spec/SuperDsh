"""空间配准、平面退化与接合回退的合成工程回归，不访问宿主配置。"""

from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_axes import orient, seat_rims
from toolkits.studio_chat.craft_blocking import visibility_guard
from toolkits.studio_chat.craft_containment import _nest
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_district import neighborhoods
from toolkits.studio_chat.craft_islands import bridge_layers
from toolkits.studio_chat.craft_layout import Layout
from toolkits.studio_chat.craft_register import register
from toolkits.studio_chat.craft_silhouette import _sections
from toolkits.studio_chat.craft_stage import construct
from toolkits.studio_chat.craft_trace import compile_trace, trace
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_contacts import joint_gaps
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest


def test_solid_sections_do_not_fill_empty_space_between_two_branches() -> None:
    mask = np.zeros((36, 42), dtype=bool)
    mask[2:9] = True
    mask[22:28] = True
    solid = _sections(mask, 0, 0, solid=True)
    outline = _sections(mask, 0, 0)
    assert all((lo, hi) == (4, 18) for _, lo, hi in solid)
    assert all((lo, hi) == (4, 56) for _, lo, hi in outline)


def _lens() -> Lens:
    return Lens.model_validate(
        dict(
            title="构件",
            concept="明暗",
            silhouette="纵向",
            rect=[260, 200, 940, 500],
            form="organic",
            motion="rigid",
            horizonY=350,
            groundY=540,
            fov=54,
            sky="#010101",
            horizon="#010101",
            fog="#343546",
            extinction=0.14,
            ambient=0.45,
            sun={"direction": [1, 1, 1]},
            bloom=0,
            ground="solid",
            floorColor="#443322",
            wave=0,
            reflection=0,
        )
    )


def _body() -> Record:
    data = _lens().world()
    data.update(
        width=384,
        height=224,
        materials=[{"id": "m", "color": "#f4f4ee", "emission": 1.5}],
        meshes=[{"id": "cube", "type": "box"}],
        objects=[
            {
                "id": "bar",
                "position": [0, data["camera"]["eye"][1], -20],
                "scale": [14, 3, 1],
                "material": "m",
                "mesh": "cube",
            }
        ],
    )
    return data


def test_registration_measures_instead_of_reusing_pixels() -> None:
    target = _body()
    scene = deepcopy(target)
    scene["objects"][0]["position"][0] = 1.5
    pixels = render_scene(target)
    journal: dict[str, bytes] = {}
    task = CreativeSession("比例", lambda _: {}, pixels, journal.__setitem__)
    candidate = register(task, scene, _lens().rect)
    assert candidate["meshes"] == scene["meshes"] and scene["objects"][0]["position"][0] == 1.5
    assert abs(candidate["objects"][0]["position"][0]) < 0.3 and "registration.json" in journal
    axis = trace(pixels, _lens())
    assert axis["axis"] == "x" and len(axis["sections"]) >= 12
    raw = {"pieces": [{"kind": "trace", "id": key, "material": "m"} for key in ("one", "two")]}
    result = compile_trace(raw, axis)
    assert raw["pieces"][0]["kind"] == "trace"
    assert result["pieces"][0]["points"][4][-1] < result["pieces"][1]["points"][4][-1]
    with pytest.raises(ValueError):
        compile_trace({"pieces": raw["pieces"] * 2}, axis)


@pytest.mark.parametrize("ratio", [0.01, 5, True, float("nan")])
def test_trace_limits(ratio: object) -> None:
    with pytest.raises(ValueError):
        compile_trace(
            {"pieces": [{"kind": "trace", "depthRatio": ratio}]}, {"sections": [[0, 1, 0, 2]]}
        )


@pytest.mark.parametrize("setting", ["urban", "heritage"])
def test_streets_have_different_architectural_constraints(setting: str) -> None:
    base = dict(
        kind="facade",
        side="both",
        near=0.2,
        far=5,
        gap=0.35,
        height=1.0,
        count=6,
        base="#222233",
        accent="#bb6666",
        irregularity=0.4,
    )
    layout = Layout.model_validate(
        dict(
            setting=setting,
            seed=371,
            lettering=["AB", "小店"],
            palette=["#cc4466", "#4499cc"],
            lampPower=1,
            dust=[],
            solarDisc=False,
            courses=[base, {**base, "kind": "terrace"}, {**base, "kind": "span", "side": "cross"}],
        )
    )
    bounded = neighborhoods(_lens(), layout)
    assert (bounded.courses[0].kind == "gable") == (setting == "heritage")
    assert layout.courses[0].kind == "facade"
    out = construct(_body(), _lens(), layout)
    scene, mesh = prepare_rest(out)
    assert 25 < len(scene.objects) <= 512 and len(mesh.triangles) <= 40000
    assert out == construct(_body(), _lens(), layout)


def test_two_supports_move_as_a_whole() -> None:
    model = _body()
    model["objects"] = [
        {"id": name, "mesh": "cube", "material": "m", "position": [x, y, -20]}
        for name, x, y in (("one", -1, 1), ("two", 1, 1), ("top", -1, 2.32), ("edge", 1, 2.32))
    ]
    pairs = [("top", "one"), ("edge", "two")]
    assert bridge_layers(model, pairs[:1]) == (model, {})
    updated, log = bridge_layers(model, pairs)
    assert log["changed"] and max(joint_gaps(updated, pairs)) < 1e-5
    assert model["objects"][2]["position"][1] == 2.32
    assert updated["objects"][0] == model["objects"][0]


def test_align_real_axes_and_verify_contact() -> None:
    model = _body()
    model["meshes"] = [
        {"id": "a", "type": "lathe", "profile": [[0, -0.3], [1, 0.3]]},
        {"id": "b", "type": "torus", "tube": 0.05},
    ]
    model["objects"] = [
        {"id": k, "mesh": k, "position": [0, 2, -20], "material": "m", "scale": [s, s, s]}
        for k, s in [("a", 1), ("b", 2)]
    ]
    turned, keys = orient(model, {"axes": [{"id": "b", "axis": [0, 0, 1]}]})
    assert keys == ["b"]
    fitted, changed = seat_rims(turned, {"members": [{"id": "a", "parent": "b", "joint": "touch"}]})
    assert changed == ["a"] and joint_gaps(fitted, [("a", "b")])[0] < 1e-5
    reversed_fit, changed = seat_rims(
        turned, {"members": [{"id": "b", "parent": "a", "joint": "touch"}]}
    )
    assert changed == ["a"] and reversed_fit == fitted
    assert np.allclose(_rotation(fitted["objects"][0]["rotation"])[:, 1], [0, 0, 1])
    with pytest.raises(ValueError):
        orient(model, {"axes": [{"id": "b", "axis": [1, 1, 1]}]})


def test_nested_panel_inside_translucent_body() -> None:
    spec = _body()
    spec["materials"][0]["opacity"] = 0.66
    spec["meshes"] = [
        {"id": "base", "type": "loft", "sections": [[t, 0, 0, 1, 1] for t in (-3, 0, 3)]},
        {
            "id": "leaf",
            "type": "patch",
            "grid": [[[x, y, 0] for x in (-0.4, 0, 0.4)] for y in (-0.3, 0, 0.3)],
        },
    ]
    spec["objects"] = [
        {"id": k, "mesh": k, "position": [0, h, -20], "material": "m"}
        for k, h in [("base", 4), ("leaf", 5.5)]
    ]
    result, report = _nest(spec, "leaf", "base")
    assert report["changed"] and report["outsideAfter"] < report["outsideBefore"]
    assert result["objects"][0] == spec["objects"][0]


def test_optical_regression_and_invalid_request_bounds() -> None:
    old = {"pixels": 100, "hidden": [], "transmission": 0.63, "outside": 0.12}
    assert len(visibility_guard(old, {**old, "outside": 0.45, "transmission": 0.28})) == 2
    assert not visibility_guard(old, old)
    task = CreativeSession("结构", lambda _: {"model": "deepseek-flash", "choices": []})
    with pytest.raises(ValueError):
        task.ask("intent", "", {}, lambda _: None, attempts=0)
    with pytest.raises(InvalidCandidate):
        task.ask("intent", "", {}, lambda _: None, attempts=1)
    assert task.calls == 1
