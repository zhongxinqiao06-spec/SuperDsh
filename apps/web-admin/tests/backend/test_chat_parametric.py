"""参数化主体在透视、负轴、跨度变化及重复渲染下的独立回归。"""

import json
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_mounts import axial_layout
from toolkits.studio_chat.craft_parametric import compile_parameters
from toolkits.studio_chat.craft_sculpt import sculpt, sculpture
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene import render_observed, render_scene
from toolkits.studio_chat.scene_contacts import joint_gaps
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.scene_occlusion import occlusion_report


def _lens() -> Lens:
    return Lens.model_validate(
        dict(
            title="结构验证",
            concept="组合件",
            rect=[235, 140, 965, 560],
            silhouette="多视图",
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


def _primary(j: int = 0, sign: int = 1) -> Structure:
    size = [30, 46, 32]
    size[j] = 180
    f = dict(
        id="spine",
        axis=[sign if i == j else 0 for i in range(3)],
        size=size,
        kind="long",
        cavity="none",
        sections=[[0.1, 0.5], [0.3, 0.8], [0.5, 1.0], [0.7, 0.7], [0.9, 0.45]],
    )
    return Structure.model_validate(dict(forms=[f], supports=[], branches=[]))


def _part(key: str, shape: str = "box", **kw: object) -> Record:
    return dict(id=key, material="ink", kind="param", shape=shape, **kw)


def _payload(*parts: Record) -> Record:
    return {"materials": [{"id": "ink", "color": "#7098CF"}], "pieces": list(parts)}


def _mesh(data: Record, t: Structure) -> Record:
    raw, _ = compile_parameters(data, t, _lens())
    return sculpture(_lens(), raw, framed=False)


@pytest.mark.parametrize("axis", range(3))
@pytest.mark.parametrize("sign", [-1, 1])
@pytest.mark.parametrize("shape", ["cylinder", "loft"])
def test_axis_and_world_size_survive_projection(axis: int, sign: int, shape: str) -> None:
    design = _primary(axis, sign)
    data = _payload(_part("spine", shape, at=[475, 307, 60]))
    saved = deepcopy(data)
    s = _mesh(data, design)
    _, mesh = prepare_rest(s)
    extent = np.ptp(mesh.triangles.reshape(-1, 3), axis=0)
    expected = np.asarray(design.forms[0].size)
    assert np.allclose(extent / extent[axis], expected / expected[axis], rtol=0.015)
    if shape == "loft":
        stations = s["meshes"][0]["sections"]
        assert len(stations) == 7 and stations[-1][axis] * sign > 0
    assert data == saved


def test_relative_sizes_and_two_ends_follow_changed_root() -> None:
    dims = _primary()
    data = _payload(
        _part("far", relative="spine", ratio=[0.2, 1, 1], mount=[dict(parent="spine", side="x+")]),
        _part("spine", "cylinder", at=[567, 311, -100]),
        _part("near", size=[35, 65, 68], mount=[dict(parent="spine", side="x-")]),
    )
    for length in [180, 255]:
        dims.forms[0].size[0] = length
        raw, trace = compile_parameters(data, dims, _lens())
        assert trace["sizes"]["far"][0] == pytest.approx(length * 0.2)
        assert trace["centers"]["far"][0] - trace["centers"]["spine"][0] == pytest.approx(
            length * 0.6
        )
        scene = sculpture(_lens(), raw, framed=False)
        assert max(joint_gaps(scene, [("far", "spine"), ("near", "spine")])) < 1e-5


def test_partial_span_solves_before_meshing() -> None:
    dims = _primary()
    data = _payload(
        _part("spine", at=[440, 350, 0]),
        _part("base", at=[810, 350, 0], size=[80, 90, 90]),
        _part(
            "beam",
            "cylinder",
            span=True,
            size=[1, 10, 10],
            mount=[dict(parent="spine", side="x+"), dict(parent="base", side="x-")],
        ),
    )
    raw, trace = compile_parameters(data, dims, _lens())
    assert trace["sizes"]["beam"] == pytest.approx([240, 10, 10])
    scene = sculpture(_lens(), raw, framed=False)
    assert max(joint_gaps(scene, [("beam", "spine"), ("beam", "base")])) < 1e-5


@pytest.mark.parametrize(
    "part",
    [
        _part("spine", at=[600, 350, 0], size=[1, 1, 1]),
        _part("spine", "loft", at=[600, 350, 0], thickness=[0.8, 0.2, 0.5]),
        _part("spine", "loft", at=[600, 350, 0], tips=[1, 1.2]),
        _part("spine", at=[600, 350, 9000]),
        _part("spine", mount=[dict(parent="unknown", side="x-")]),
        _part("extra", relative="extra", ratio=[1, 1, 1], at=[600, 350, 0]),
        _part("extra", size=[5, 5, 5], span=True),
        _part("extra", size=[5, 5, 5], mount=[]),
        _part("extra", size=[5, 5, 5], at=[0, 0, float("nan")]),
    ],
)
def test_bad_parameters_do_not_start_mesh(part: Record) -> None:
    with pytest.raises(ValueError):
        compile_parameters(_payload(part), _primary(), _lens())


def test_one_answer_makes_editable_control_points_and_same_observation() -> None:
    data = _payload(_part("spine", "loft", at=[600, 350, 0], thickness=[0.25, 0.62, 1, 0.55, 0.2]))
    files: dict[str, bytes] = {}

    def send(request: Record) -> Record:
        assert 'kind:"param"' in request["messages"][0]["content"]
        return {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(data)}}],
        }

    session = CreativeSession("连续实体", send, journal=files.__setitem__)
    scene, raw = sculpt(session, _lens(), targets=_primary())
    assert raw["pieces"][0]["kind"] == "loft"
    assert session.calls == 1 and "parameters.json" in files
    scene.update(width=240, height=140, samples=1)
    ids = {"spine"}
    for alpha in (1, 0.35):
        scene["materials"][0]["opacity"] = alpha
        frame, report = render_observed(scene, ids)
        assert frame == render_scene(scene)
        assert report == occlusion_report(scene, ids)["objects"]
    with pytest.raises(ValueError, match="单样本"):
        render_observed({**scene, "samples": 4}, ids)


def test_legacy_payload_is_not_reinterpreted() -> None:
    data = _payload(
        {"kind": "box", "id": "unit", "size": [5, 5, 5], "material": "ink", "at": [600, 350, 0]}
    )
    assert compile_parameters(data, _primary(), _lens()) == (data, {})


def _mount_fixture() -> tuple[Record, Structure, Record]:
    targets = _primary().model_dump()
    targets["forms"].append(
        {**targets["forms"][0], "id": "cap", "size": [36, 36, 36], "kind": "free"}
    )
    targets["supports"] = [dict(load="cap", bases=["spine"])]
    data = _payload(
        *(
            dict(id=f["id"], material="ink", kind="box", at=[600, 350, 0], size=f["size"])
            for f in targets["forms"]
        )
    )
    plan = dict(
        proportions="两件直接承托",
        members=[
            dict(id="spine", shape="横向长条"),
            dict(id="cap", shape="短件", parent="spine", joint="touch"),
        ],
        joints=[dict(child="cap", parent="spine", end="body")],
    )
    return data, Structure.model_validate(targets), plan


def test_support_contract_overrides_overlapping_placement_without_changing_sizes() -> None:
    data, dims, plan = _mount_fixture()
    data["pieces"][1]["at"][0] += 21
    original = deepcopy(data)
    raw, report = compile_parameters(data, dims, _lens(), plan)
    assert report["inferred"] and data == original
    assert report["centers"]["cap"] == pytest.approx([21, 41, 0])
    spec = sculpture(_lens(), raw, framed=False)
    assert max(joint_gaps(spec, [("spine", "cap")])) < 1e-5


@pytest.mark.parametrize(
    "field",
    [
        "rotation",
        "size",
        "joints",
        "unsupported",
        "via",
        "unknown",
        "wrong_type",
        "clearance",
        "outside",
    ],
)
def test_ambiguous_mounts_never_replace_the_raw_piece(field: str) -> None:
    data, dims, plan = _mount_fixture()
    cap = data["pieces"][1]
    if field == "rotation":
        cap["rotation"] = [20, 0, 0]
    elif field == "size":
        cap["size"] = [99, 60, 49]
    elif field == "joints":
        plan["joints"] = []
    elif field == "unsupported":
        dims.supports = []
    elif field == "via":
        plan["joints"][0]["via"] = "invalid"
    elif field == "unknown":
        cap["invalid"] = 1
    elif field == "outside":
        cap["at"][0] += 400
    elif field == "wrong_type":
        cap["kind"] = "cone"
    else:
        plan["members"][1]["joint"] = "clearance"
    assert compile_parameters(data, dims, _lens(), plan) == (data, {})


@pytest.mark.parametrize("sign", [-1, 1])
def test_two_terminal_anchors_respect_direction_of_the_rod(sign: int) -> None:
    data, dims, plan = _mount_fixture()
    dims.supports = []
    dims.forms[0].axis[0] = sign
    dims.forms.append(dims.forms[1].model_copy(update={"id": "tip"}))
    data["pieces"].append({**data["pieces"][1], "id": "tip"})
    plan["members"].append({**plan["members"][1], "id": "tip"})
    plan["joints"] = [
        dict(child="spine", parent="cap", end="start"),
        dict(child="spine", parent="tip", end="end"),
    ]
    _, report = compile_parameters(data, dims, _lens(), plan)
    assert report["centers"]["cap"] == pytest.approx([-sign * 108, 0, 0])
    assert report["centers"]["tip"] == pytest.approx([sign * 108, 0, 0])
    plan["members"][0]["profile"] = "rod"
    layout = next(iter(axial_layout(plan, dims).values()))[0]["外接面相切"]
    assert layout["端件中心"] == {"cap": -sign * 108, "tip": sign * 108}
    assert layout["外包络全长"] == 252 and layout["两端间净距"] == 180
    plan["joints"][0]["via"] = "other"
    assert not axial_layout(plan, dims)


@pytest.mark.parametrize("mode", ["face", "seat"])
@pytest.mark.parametrize("sign", [-1, 1])
def test_frozen_assembly_and_geometric_witness_match(mode: str, sign: int) -> None:
    _, dims, plan = _mount_fixture()
    dims.supports = []
    dims.forms[0].axis[0] = sign
    dims.forms[1].size = [80.0] * 3
    dims.forms.append(dims.forms[1].model_copy(update={"id": "tip"}))
    plan["members"].append({**plan["members"][1], "id": "tip"})
    for item in plan["members"]:
        item["tier"] = "core"
    plan["members"][0].update(profile="rod", endFit=mode)
    plan["joints"] = [
        dict(child="spine", parent="cap", end="start"),
        dict(child="spine", parent="tip", end="end"),
    ]
    dims.bind(plan)
    data = _payload(
        _part("spine", "cylinder", at=[600, 350, 0]),
        _part("cap", "sphere", at=[20, 53, 2]),
        _part("tip", "sphere"),
    )
    _, report = compile_parameters(data, dims, _lens(), plan)
    offset = sign * (130 if mode == "face" else 90 + np.sqrt(40**2 - 23**2))
    assert report["centers"]["cap"] == pytest.approx([-offset, 0, 0])
    assert report["centers"]["tip"] == pytest.approx([offset, 0, 0])
    row = next(iter(axial_layout(plan, dims).values()))[0]
    assert row["按装配约束实际执行，取代原绝对位置估计"]["中心距"] == pytest.approx(2 * abs(offset))
    dims.forms[2].cavity = "through"
    with pytest.raises(ValueError, match="空腔"):
        dims.bind(plan)
    if mode == "seat":
        dims.forms[2].cavity = "none"
        dims.forms[2].size = [30.0] * 3
        with pytest.raises(ValueError, match="超出"):
            dims.bind(plan)
        dims.forms[2].size = [1000.0, 50.0, 50.0]
        with pytest.raises(ValueError, match="嵌合深度"):
            dims.bind(plan)


def test_subpixel_cylinder_seats_on_ellipsoid_without_changing_component_ratios() -> None:
    design = _primary()
    design.forms[0].size = [1.2, 0.18, 0.24]
    data = _payload(
        _part("spine", "cylinder", at=[500, 380, 0]),
        _part(
            "tip",
            "sphere",
            size=[0.8, 0.6, 0.96],
            mount=[dict(parent="spine", side="x+", seat=True)],
        ),
    )
    raw, trace = compile_parameters(data, design, _lens())
    unit = trace["unitScale"]
    assert unit > 1 and trace["sizes"]["spine"] == pytest.approx(
        [unit * v for v in design.forms[0].size]
    )
    delta = np.subtract(trace["centers"]["tip"], trace["centers"]["spine"]) / unit
    assert delta == pytest.approx([0.6 + 0.4 * np.sqrt(1 - 0.3**2), 0, 0])
    scene = sculpture(_lens(), raw)
    assert len(scene["objects"]) == 2
    assert data["pieces"][0]["at"] == [500, 380, 0] and design.forms[0].size == [1.2, 0.18, 0.24]


@pytest.mark.parametrize("change", [{"gap": 2}, {"side": "z+"}, {"offset": [0, 0.1, 0]}])
def test_seat_requires_coaxial_contact(change: Record) -> None:
    data = _payload(
        _part("spine", "cylinder", at=[500, 380, 0]),
        _part(
            "tip",
            "sphere",
            size=[80, 90, 100],
            mount=[{**dict(parent="spine", side="x+", seat=True), **change}],
        ),
    )
    with pytest.raises(ValueError, match="同轴"):
        compile_parameters(data, _primary(), _lens())
