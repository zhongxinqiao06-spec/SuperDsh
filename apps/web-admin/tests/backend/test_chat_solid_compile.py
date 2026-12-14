"""骨架的成对预演与正式放样，验证真实网格、端口和身份。"""

from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_branch_surface import _forks, _guard
from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_rig_design import RigDraft
from toolkits.studio_chat.craft_rig_layout import layout_rig
from toolkits.studio_chat.craft_rig_mesh import mesh_rig
from toolkits.studio_chat.craft_rig_sheet import sheet_axes
from toolkits.studio_chat.craft_rig_solver import solve_rig
from toolkits.studio_chat.craft_sculpt import sculpture
from toolkits.studio_chat.craft_seam_fusion import _pairs
from toolkits.studio_chat.craft_solid_compile import compile_solids, isolate_seams
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest


def _lens() -> Lens:
    return Lens.model_validate(
        dict(
            title="结构样件",
            concept="三维接头",
            rect=[120, 80, 970, 550],
            silhouette="多视图",
            form="assembly",
            motion="rigid",
            horizonY=215,
            groundY=605,
            fov=51,
            sky="#8899aa",
            horizon="#aabbcc",
            fog="#aaeeee",
            extinction=0,
            ambient=0.3,
            sun=dict(direction=[1, 1, 1]),
            bloom=0,
            ground="solid",
            floorColor="#333333",
            wave=0,
            reflection=0,
        )
    )


def _guide(first: list[float], last: list[float], r: float) -> Record:
    return dict(
        center=((np.array(first) + last) * 0.5).tolist(), start=first, end=last, radius=[r, r]
    )


def _sample(seam: bool = False) -> tuple[Record, Structure, Record, Record]:
    parts: Record = dict(a=_guide([0, -120, 0], [0, 0, 0], 6))
    branches = []
    if seam:
        parts.update(b=_guide([0, 0, 0], [0, 110, 0], 5))
    else:
        parts.update(b=_guide([0, 0, 0], [-100, 46, 12], 3), c=_guide([0, 0, 0], [100, 46, -12], 3))
        branches = [dict(root="a", arms=["b", "c"], count=2, sharedRoot=True, fused=True)]
    members = []
    forms = []
    for key, p in parts.items():
        delta = np.array(p["end"]) - p["start"]
        axis = delta / np.linalg.norm(delta)
        size = np.abs(delta) + 2 * p["radius"][0] * np.sqrt(1 - axis**2)
        forms.append(
            dict(
                id=key,
                kind="long",
                axis=axis.tolist(),
                size=size.tolist(),
                sections="constant",
                cavity="none",
            )
        )
        m: Record = dict(
            id=key,
            shape="变截面实心",
            tier="core",
            profile="volume",
            joint="free",
            show=True,
            faces=3000,
        )
        if key != "a":
            m.update(parent="a", joint="touch", continuous=seam)
        members.append(m)
    plan = dict(members=members, joints=[], proportions="同轴结构")
    target = Structure.model_validate(dict(forms=forms, branches=branches, supports=[]))
    return plan, target, parts, {k: dict(material="base") for k in parts}


def _mesh(pieces: list[Record]) -> Record:
    return sculpture(
        _lens(),
        dict(materials=[dict(id="base", color="#CC8844")], pieces=pieces, hologram=[]),
        framed=False,
    )


def _closed(spec: Record) -> int:
    tri = prepare_rest(spec)[1].triangles
    verts, idx = np.unique(tri.reshape(-1, 3), axis=0, return_inverse=True)
    ids = idx.reshape(-1, 3)
    edges = np.stack((ids, np.roll(ids, -1, axis=1)), axis=-1).reshape(-1, 2)
    key, counts = np.unique(edges, axis=0, return_counts=True)
    assert (counts == 1).all()
    assert np.array_equal(np.unique(edges[:, ::-1], axis=0), key)
    assert len(verts) - len(edges) // 2 + len(tri) == 2
    return len(tri)


def test_coarse_and_full_fork_are_closed_and_share_shape() -> None:
    args = _sample()
    original = deepcopy(args)
    plan, t, _, _ = args
    geometry = []
    costs = []
    for coarse in (True, False):
        pieces = compile_solids(*args, coarse=coarse, lens=_lens())
        assert [p["id"] for p in pieces] == ["a", "b", "c"]
        geometry.append([p["points"] for p in pieces])
        sc = _mesh(pieces)
        joined = {**sc, "forks": _forks(sc, plan, t)}
        costs.append(_closed(joined))
        _guard(measure_core(sc, plan, t), measure_core(joined, plan, t), t)
    assert 0 < costs[0] < costs[1] < 1733
    assert geometry[0] == geometry[1] and args == original


@pytest.mark.parametrize("coarse", [False, True])
def test_shared_seam_removes_both_caps(coarse: bool) -> None:
    plan, t, parts, d = _sample(True)
    pieces = compile_solids(plan, t, parts, d, lens=_lens(), coarse=coarse)
    assert pieces[0]["points"][-1] == pieces[1]["points"][0]
    sc = _mesh(pieces)
    seams = _pairs(sc, plan, t)
    assert len(seams) == 1
    assert _closed({**sc, "seams": seams}) < len(prepare_rest(sc)[1].triangles)


@pytest.mark.parametrize("kind", ["loft", "box", "cylinder", "sphere"])
@pytest.mark.parametrize("axis", [[0, 0, 120], [-100, -40, 60], [0, -120, 0]])
def test_projection_recovers_exact_endpoints(kind: str, axis: list[float]) -> None:
    plan, t, parts, _ = _sample(True)
    plan["members"][1]["continuous"] = False
    start = np.array([13.0, -20.0, 34.0])
    end = start + axis
    parts["a"] = _guide(start.tolist(), end.tolist(), 8)
    pieces = compile_solids(plan, t, parts, dict(a=dict(kind=kind, material="base")), lens=_lens())
    sc = _mesh(pieces)
    obj = sc["objects"][0]
    pitch = 20 * np.tan(np.deg2rad(_lens().fov) * 0.5) / 350
    if kind == "loft":
        first = np.asarray(obj["position"])
        last = first + np.asarray(sc["meshes"][0]["sections"][-1][:3])
    else:
        off = _rotation(obj["rotation"])[:, 1] * obj["scale"][1] / 2
        first = np.array(obj["position"]) - off
        last = np.array(obj["position"]) + off
    assert last - first == pytest.approx(np.asarray(axis) * pitch, abs=3e-6)


def test_curved_form_retains_control_sections_and_first_edge() -> None:
    plan, t, parts, designs = _sample()
    designs["b"]["bend"] = [0, 10, 0]
    pieces = compile_solids(plan, t, parts, designs)
    points = np.array(pieces[1]["points"])
    assert points[0, :3].tolist() == [600, 350, 0]
    assert points[-1, :3].tolist() == [500, 304, 12]
    assert np.allclose(np.cross(points[1, :3] - points[0, :3], points[-1, :3] - points[0, :3]), 0)
    assert np.min(points[:, 1] - (350 + 0.46 * (points[:, 0] - 600))) < -1
    assert np.allclose(points[3:, 3:], 3)


@pytest.mark.parametrize(
    "key,value",
    [
        ("start", [1, 0, 0]),
        ("end", [0, 0, 0]),
        ("start", [float("nan"), 0, 0]),
        ("radius", [2, 0]),
        ("radius", [-1, 1]),
    ],
)
def test_bad_anchor_fails_before_mesh(key: str, value: object) -> None:
    args = _sample()
    args[2]["b"][key] = value
    with pytest.raises(ValueError):
        compile_solids(*args)


def test_groups_cannot_be_partially_compiled() -> None:
    plan, t, parts, d = _sample()
    del d["b"]
    with pytest.raises(ValueError, match="整组"):
        compile_solids(plan, t, parts, d)
    t.branches = []
    plan["chains"] = [dict(parts=["a", "b"])]
    with pytest.raises(ValueError, match="整组"):
        compile_solids(plan, t, parts, d)
    plan.pop("chains")
    d["ghost"] = dict(material="m")
    with pytest.raises(ValueError, match="核心件"):
        compile_solids(plan, t, parts, d)


def test_forbid_wrong_fork_type_and_vessel_substitution() -> None:
    plan, t, parts, d = _sample()
    d["a"]["kind"] = "sphere"
    with pytest.raises(ValueError, match="loft"):
        compile_solids(plan, t, parts, d)
    plan["members"][0]["profile"] = "vessel"
    t.forms[0].cavity = "open"
    t.branches = []
    with pytest.raises(ValueError, match="实心"):
        compile_solids(plan, t, parts, d)


def _identical(coarse: bool) -> tuple[Record, Record, Structure]:
    plan, t, parts, d = _sample(True)
    lens = _lens().model_copy(update={"horizonY": 350.0, "fov": 90.0})
    parts["a"] = _guide([-175, 0, 0], [0, 0, 0], 6)
    parts["b"] = _guide([0, 0, 0], [175, 0, 0], 6)
    for f in t.forms:
        f.size = [175, 12, 12]
        f.axis = [1, 0, 0]
    pieces = compile_solids(plan, t, parts, d, coarse=coarse, lens=lens)
    scene = sculpture(
        lens, dict(materials=[dict(id="base", color="#000000")], pieces=pieces), framed=False
    )
    return scene, plan, t


@pytest.mark.parametrize("coarse", [True, False])
def test_isolate_equal_seams_preserves_all_vertices(coarse: bool) -> None:
    sc, plan, t = _identical(coarse)
    assert len(sc["meshes"]) == 1 and not _pairs(sc, plan, t)
    original = deepcopy(sc)
    isolated = isolate_seams(sc, plan, t)
    assert sc == original and len(isolated["meshes"]) == 2
    assert np.array_equal(prepare_rest(sc)[1].triangles, prepare_rest(isolated)[1].triangles)
    seams = _pairs(isolated, plan, t)
    assert len(seams) == 1
    _closed({**isolated, "seams": seams})
    assert isolate_seams(isolated, plan, t) is isolated
    isolated["meshes"][1]["sections"][0][3] = 3.0
    assert isolated["meshes"][0]["sections"] != isolated["meshes"][1]["sections"]
    assert sc == original


def test_retains_common_template_for_external_users() -> None:
    sc, plan, t = _identical(True)
    key = sc["meshes"][0]["id"]
    sc["objects"].append({**sc["objects"][0], "id": "outside"})
    sc["meshes"].append(dict(id="rig.seam.0", type="box"))
    result = isolate_seams(sc, plan, t)
    assert result["objects"][2]["mesh"] == key and len(result["meshes"]) == 4
    assert len({m["id"] for m in result["meshes"]}) == 4
    assert len(_pairs(result, plan, t)) == 1
    sc["meshes"].extend(dict(id=f"mesh.{i}", type="box") for i in range(46))
    with pytest.raises(ValueError, match="超出"):
        isolate_seams(sc, plan, t)


def _sheet(n: list[float], size: list[float]) -> tuple[Record, Structure, Record]:
    plan: Record = dict(
        members=[dict(id="a", tier="core", profile="sheet", joint="free", shape="实心薄片")],
        joints=[],
    )
    t = Structure.model_validate(
        dict(
            forms=[
                dict(id="a", axis=n, size=size, kind="normal", sections="constant", cavity="none")
            ],
            branches=[],
            supports=[],
        )
    )
    return plan, t, {"a": {"center": [0, 0, 0]}}


@pytest.mark.parametrize("coarse", [True, False])
@pytest.mark.parametrize(
    ("normal", "size", "chord"),
    [
        ([0.0, 0.0, 1.0], [100.0, 36.0, 5.0], [1.0, 0.0, 0.0]),
        ([0.0, 1.0, 0.0], [36.0, 5.0, 100.0], [0.0, 0.0, 1.0]),
        ([1.0, 0.0, 0.0], [5.0, 100.0, 36.0], [0.0, -1.0, 0.0]),
    ],
)
def test_thin_plane_normal_is_not_path(
    normal: list[float], size: list[float], chord: list[float], coarse: bool
) -> None:
    plan, t, a = _sheet(normal, size)
    a["a"]["chord"] = chord
    original = t.model_copy(deep=True)
    solved = sheet_axes(plan, t, a)
    assert t == original and solved.forms[0].axis == chord and "chord" not in a["a"]
    assert a["a"]["length"] == pytest.approx(100)
    rig = solve_rig(plan, solved, a)
    pieces = compile_solids(
        plan, t, rig["parts"], dict(a=dict(material="base")), coarse=coarse, lens=_lens()
    )
    payload = dict(materials=[dict(id="base", color="#337744")], pieces=pieces)
    spec = sculpture(_lens(), payload, framed=False, solved=True)
    tri = prepare_rest(spec)[1].triangles.reshape(-1, 3).astype(float)
    _, _, basis = np.linalg.svd(tri - tri.mean(axis=0), full_matrices=False)
    assert abs(basis[-1] @ normal) == pytest.approx(1, abs=0.0001)
    pitch = 20 * np.tan(np.deg2rad(_lens().fov) * 0.5) / 350
    assert np.ptp(tri @ normal) == pytest.approx(5 * pitch, abs=2e-5)
    with pytest.raises(ValueError):
        sculpture(_lens(), payload, framed=False)


def test_projected_plate_opposition_and_preserved_anchors() -> None:
    plan, t, _, _ = _sample()
    t.branches[0].opposedAxis = "x"
    anchors: Record = {k: dict(center=[0, 0, 0]) for k in "abc"}
    for i in (1, 2):
        plan["members"][i]["profile"] = "sheet"
        f = t.forms[i]
        f.kind = "normal"
        f.size = [80, 30, 4]
        f.axis = [0, 0, 1]
    probe = sheet_axes(plan, t, anchors)
    assert [f.axis[0] for f in probe.forms[1:]] == [-1.0, 1.0]
    anchors["c"]["chord"] = [-1, 0, 0]
    original = deepcopy(anchors)
    with pytest.raises(ValueError, match="opposedAxis"):
        sheet_axes(plan, t, anchors)
    assert anchors == original


@pytest.mark.parametrize("direction", [[0, 0, 1], [0, 0, 0], [1, 1], [1, 0, float("inf")]])
def test_chord_must_be_a_valid_tangent(direction: list[float]) -> None:
    plan, t, a = _sheet([0, 0, 1], [100, 25, 5])
    a["a"]["chord"] = direction
    with pytest.raises(ValueError, match="chord"):
        sheet_axes(plan, t, a)


def test_thickness_incompatible_with_normal_is_rejected() -> None:
    with pytest.raises(ValueError, match="法向"):
        sheet_axes(*_sheet([1, 0, 0], [60, 15, 4]))


def _sheet_assembly() -> tuple[Record, Structure, RigDraft]:
    plan, target, _, _ = _sample()
    target.branches[0].opposedAxis = "y"
    target.forms[0].sections = [[0.1, 0.75], [0.25, 1], [0.5, 0.85], [0.75, 0.6], [0.9, 0.22]]
    target.forms[0].size = [42, 160, 29]
    parts: Record = dict(a=dict(center=[0, -80, 0], material="a"))
    for index, key in enumerate(("b", "c"), 1):
        plan["members"][index]["profile"] = "sheet"
        form = target.forms[index]
        form.kind = "normal"
        form.axis = [0, 0, 1]
        form.size = [65, 42, 8]
        sign = index * 2 - 3
        parts[key] = dict(
            center=[sign * 26, 15, 0],
            material="a",
            chord=[0.2, sign * 0.9, 0.25],
            bend=[0, 0, 10],
            outline=[[0.1, 0.6], [0.3, 0.88], [0.5, 1], [0.7, 0.7], [0.9, 0.3]],
        )
    draft = RigDraft.model_validate(dict(parts=parts, materials=[dict(id="a", color="#fdfdfd")]))
    return plan, target, draft


@pytest.mark.parametrize("coarse", [True, False])
def test_fork_reprojects_backtracking_sheets_before_full_validation(coarse: bool) -> None:
    plan, target, draft = _sheet_assembly()
    original = deepcopy((plan, target, draft))
    candidate = layout_rig(plan, target, draft)
    assert original == (plan, target, draft)
    assert candidate.targets.branches[0].opposedAxis == "x"
    assert candidate.rig["axisCorrections"][0]["before"] == "y"
    assert len(candidate.rig["bendCorrections"]) == 2
    for i, k in enumerate(("b", "c")):
        assert candidate.design.parts[k].chord == [2 * i - 1, 0, 0]
        assert candidate.design.parts[k].bend == [0, 0, 0]
    spec, _ = mesh_rig(plan, candidate, _lens(), coarse=coarse)
    joined = {**spec, "forks": _forks(spec, plan, candidate.targets)}
    assert _closed(joined) > 0
    before = measure_core(spec, plan, candidate.targets)
    after = measure_core(joined, plan, candidate.targets)
    _guard(before, after, candidate.targets)
    assert not after["issues"]
    assert after["load"]["branches"][0]["junction"]["verified"]
    revised = layout_rig(plan, candidate.targets, candidate.design)
    assert "axisCorrections" not in revised.rig and "bendCorrections" not in revised.rig


def test_outline_preserves_normal_contract_and_fails_closed_on_invalid_stations() -> None:
    plan, t, a = _sheet([0, 0, 1], [100, 40, 8])
    a["a"]["chord"] = [1, 0, 0]
    result = solve_rig(plan, sheet_axes(plan, t, a), a)
    outline = [[0.1, 0.45], [0.5, 1], [0.9, 0.25]]
    design: Record = dict(a=dict(material="base", outline=outline))
    piece = compile_solids(plan, t, result["parts"], design)[0]
    assert [row[3:] for row in piece["points"][1:-1]] == [[9, 4], [20, 4], [5, 4]]
    assert all(w == 1 for _, w in t.forms[0].sections)
    design["a"]["outline"] = [outline[1], outline[0], outline[-1]]
    with pytest.raises(ValueError, match="递增"):
        compile_solids(plan, t, result["parts"], design)
    plan, t, parts, designs = _sample()
    designs["a"]["outline"] = outline
    with pytest.raises(ValueError, match="弦向"):
        compile_solids(plan, t, parts, designs)


def test_free_sheet_is_measured_on_parent_mesh_without_changing_branch_identity() -> None:
    from toolkits.studio_chat.craft_rig_design import RigNode
    from toolkits.studio_chat.craft_rig_mesh import preview_surfaces
    from toolkits.studio_chat.craft_targets import FormTarget

    plan, targets, draft = _sheet_assembly()
    plan["members"].append(
        dict(
            id="leaf",
            profile="sheet",
            parent="a",
            joint="touch",
            tier="core",
            faces=900,
            show=True,
            shape="侧片",
        )
    )
    targets.forms.append(
        FormTarget.model_validate(
            dict(
                id="leaf",
                axis=[0, 0, 1],
                kind="normal",
                cavity="none",
                size=[12, 50, 4],
                sections=[[0.08, 0.25], [0.25, 0.58], [0.5, 1.0], [0.75, 0.58], [0.92, 0.25]],
            )
        )
    )
    draft.parts["leaf"] = RigNode(
        center=[21, -100, 0],
        material="a",
        station=0.4,
        radial=[1, 0, 0],
        chord=[1, 0, 0],
        outline=[[0.1, 0.4], [0.5, 1], [0.9, 0.35]],
    )
    for key in ("b", "c"):
        draft.parts[key].chord = None
    draft.parts["a"].contour = deepcopy(targets.forms[0].sections)
    orig = deepcopy((draft, targets))
    placed = layout_rig(plan, targets, draft)
    assert (draft, targets) == orig
    assert placed.rig["leafRotations"][0]["id"] == "leaf"
    assert placed.rig["sheetSeats"][0]["station"] == 0.4
    assert placed.targets.branches[0].opposedAxis == "x"
    image, facts = preview_surfaces(plan, placed, _lens())
    assert image.startswith(b"\x89PNG")
    assert facts["surfaceGaps"]["leaf"] < 1e-4
    fine, _ = mesh_rig(plan, placed, _lens(), coarse=False)
    joined = {**fine, "forks": _forks(fine, plan, placed.targets)}
    assert measure_core(joined, plan, placed.targets)["load"]["branches"][0]["junction"]["verified"]
    _check_fit_without_seam_drift(fine, placed.rig["sheetSeats"], plan, placed.targets)
    draft.parts["leaf"].radial = [0, 1, 0]
    with pytest.raises(ValueError, match="radial"):
        layout_rig(plan, targets, draft)


def test_fused_material_requires_revision_without_mutating_raw() -> None:
    plan, targets, draft = _sheet_assembly()
    draft.materials.append(draft.materials[0].model_copy(update={"id": "accent"}))
    draft.parts["c"].material = "accent"
    draft.hologram = ["accent"]
    with pytest.raises(ValueError, match="共用材质"):
        draft.bind(plan, targets)
    revised = draft.continuous_material(targets)
    revised.bind(plan, targets)
    assert revised != draft and revised.parts["c"].material == draft.parts["a"].material
    assert draft.hologram == ["accent"] and revised.parts["a"].material in revised.hologram
    assert draft.parts["c"].material == "accent"


def _check_fit_without_seam_drift(
    fine: Record, seats: list[Record], plan: Record, targets: Structure
) -> None:
    from toolkits.studio_chat.craft_bend import _Field
    from toolkits.studio_chat.craft_fork_reference import _align, fit_fork_reference
    from toolkits.studio_chat.scene_raster import project

    frame = project(*prepare_rest({**fine, "width": 600, "height": 350, "samples": 1}))
    x = np.linspace(0, 700, 30)
    field = _Field(
        frame,
        1,
        x,
        np.full_like(x, 600.0),
        np.sin(np.pi * x / 700) * 10,
        np.ones_like(x),
        np.zeros_like(x),
    )
    original = deepcopy(fine)
    adjusted = _align(fine, "a", ["b", "c"], seats, field, 1, 1)
    assert fine == original and adjusted != fine
    joined = {**adjusted, "forks": _forks(adjusted, plan, targets)}
    assert measure_core(joined, plan, targets)["load"]["branches"][0]["junction"]["verified"]
    alt, log = fit_fork_reference(joined, b"", _lens().rect, plan, targets, {})
    assert alt is joined and not log["changed"]


def test_leaf_reconstruction_cannot_resize_frozen_parent_or_mutate_targets() -> None:
    plan, t, draft = _sheet_assembly()
    draft.parts["a"].extent = [12, 10, 1]
    with pytest.raises(ValueError, match="包络"):
        draft.bind(plan, t)
    draft.parts["a"].extent = None
    before = deepcopy(t)
    draft.parts["b"].extent = [92, 40, 8]
    layout = layout_rig(plan, t, draft)
    assert t == before and layout.targets.forms[1].size == [92, 40, 8]
