"""独立造型目标、轴向旋转剖面和实际三角面的贯通性回归，不使用模型或业务配置。"""

from copy import deepcopy
from math import sqrt

import numpy as np
import pytest

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_sculpt import sculpture
from toolkits.studio_chat.craft_section_probe import probe_shape
from toolkits.studio_chat.craft_targets import FormTarget, Structure
from toolkits.studio_chat.craft_turning import apply_axes
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import prepare_rest


def _lens() -> Lens:
    return Lens.model_validate(
        dict(
            title="测试台",
            concept="定向截面与装配",
            rect=[150, 120, 1050, 580],
            silhouette="连续实体",
            form="assembly",
            motion="rigid",
            horizonY=330,
            groundY=520,
            fov=48,
            sky="#112233",
            horizon="#223344",
            fog="#334455",
            extinction=0,
            ambient=0.3,
            sun={"direction": [1, 1, 1]},
            bloom=0,
            ground="solid",
            floorColor="#223344",
            wave=0,
            reflection=0,
        )
    )


def _form(**changes: object) -> Record:
    return {
        "id": "shaft",
        "axis": [1, -2, 3],
        "kind": "long",
        "size": [90, 125, 250],
        "sections": [[0.1, 0.28], [0.5, 0.65], [0.9, 1.0]],
        "cavity": "none",
        **changes,
    }


def _part(**changes: object) -> Record:
    return {
        "id": "shaft",
        "material": "ink",
        "kind": "turned",
        "at": [600, 350, 0],
        "diameter": 60,
        "span": 250,
        "ends": [0, 1],
        **changes,
    }


def _target(form: Record) -> Structure:
    return Structure.model_validate(dict(forms=[form], branches=[], supports=[]))


def _build(target: Structure, part: Record) -> tuple[Record, Record]:
    draft: Record = {"pieces": [part], "materials": [{"id": "ink", "color": "#5577aa"}]}
    saved, contract = deepcopy(draft), target.model_dump()
    compiled = apply_axes(draft, target)
    spec = sculpture(_lens(), compiled, framed=False)
    assert saved == draft and contract == target.model_dump()
    return compiled["pieces"][0], spec


@pytest.mark.parametrize("axis", [[1, -2, 3], [0, 0, -4], [0, -1, 0], [-3, 1, 0]])
def test_asymmetric_sections_follow_signed_world_axis_and_preserve_end_caps(
    axis: list[float],
) -> None:
    goal = _target(_form(axis=axis))
    piece, spec = _build(goal, _part(rotation=[27, 41, -50], segments=32))
    assert piece["kind"] == "lathe" and piece["segments"] == 32
    assert piece["profile"][0] == [0, -125]
    assert piece["profile"][-2:] == [[30, 125], [0, 125]]
    assert len(piece["profile"]) == 6
    scene, geometry = prepare_rest(spec)
    assert scene.objects[0].id == "shaft" and scene.objects[0].material == "ink"
    sections = goal.forms[0].sections
    actual = probe_shape(geometry.triangles, axis, "long", sections, "none")
    assert not actual["issues"]
    np.testing.assert_allclose(
        [row["actual"] for row in actual["sections"]], [0.28, 0.65, 1], atol=0.004
    )
    reversed_axis = [-x for x in axis]
    opposite = probe_shape(geometry.triangles, reversed_axis, "long", sections, "none")
    assert any("截面" in issue for issue in opposite["issues"])
    assert probe_shape(geometry.triangles, axis, "long", [], "through")["issues"]


@pytest.mark.parametrize("kind", ["turned", "torus"])
def test_through_target_yields_real_open_channel_along_tilted_axis(kind: str) -> None:
    axis = [-2.0, 3.0, -4.0]
    goal = _target(
        _form(
            kind="normal",
            axis=axis,
            sections=[[0.1, 0.96], [0.5, 1], [0.9, 0.96]],
            cavity="through",
        )
    )
    if kind == "turned":
        part = _part(bore=0.36, diameter=120, span=22, ends=[0.95, 0.95])
    else:
        part = dict(kind="torus", id="shaft", at=[600, 350, 0], size=[120, 120, 16], material="ink")
    piece, spec = _build(goal, part)
    if kind == "turned":
        assert piece["profile"][-1] == piece["profile"][0]
        assert min(r for r, _ in piece["profile"]) == pytest.approx(21.6)
    faces = prepare_rest(spec)[1].triangles
    report = probe_shape(faces, axis, "normal", goal.forms[0].sections, "through")
    assert not report["issues"] and report["cavity"]["channelRadius"] > 0
    assert not report["cavity"]["bowl"]


def test_open_basin_is_not_a_through_hole_and_respects_positive_direction() -> None:
    axis = [3.0, -2.0, -1.0]
    sections = [[p, sqrt(p)] for p in (0.1, 0.5, 0.9)]
    goal = _target(_form(axis=axis, kind="normal", cavity="bowl", sections=sections))
    part = dict(kind="basin", id="shaft", material="ink", at=[600, 350, 0], radius=72, depth=25)
    _, spec = _build(goal, part)
    faces = prepare_rest(spec)[1].triangles
    report = probe_shape(faces, axis, "normal", sections, "bowl")
    assert not report["issues"] and report["cavity"]["depth"] > 0
    assert probe_shape(faces, [-v for v in axis], "normal", [], "bowl")["issues"]
    assert probe_shape(faces, axis, "normal", [], "through")["issues"]


@pytest.mark.parametrize(
    "repeat",
    [
        dict(count=3, step=[120, 0, 0]),
        dict(orbit={"axis": "z", "center": [600, 350, 0], "count": 3, "sweep": 360}),
    ],
)
def test_turning_keeps_instance_pattern_and_identity(repeat: Record) -> None:
    piece, spec = _build(_target(_form()), _part(at=[450, 350, 0], **repeat))
    assert all(piece[k] == value for k, value in repeat.items())
    scene, _ = prepare_rest(spec)
    assert len(scene.objects) == len({o.id for o in scene.objects}) == 3
    assert all(o.id.startswith("shaft") and o.material == "ink" for o in scene.objects)
    assert len({tuple(o.position) for o in scene.objects}) == 3
    assert len(scene.meshes) == 1


def test_non_core_keeps_own_rotation_and_unrelated_parts_unchanged() -> None:
    raw = {
        "pieces": [
            _part(id="follower", rotation=[1, -2, 3], ends=[0, 0]),
            dict(kind="box", id="base", material="ink", at=[400, 440, 0], size=[50, 10, 7]),
        ]
    }
    original = deepcopy(raw)
    follower, base = apply_axes(raw, _target(_form()))["pieces"]
    assert original == raw and base == original["pieces"][1]
    assert follower["rotation"] == [1, -2, 3]
    assert follower["profile"] == [[0, -125], [30, 0], [0, 125]]


@pytest.mark.parametrize(
    "changes",
    [
        {"axis": [0, 0, 0]},
        {"axis": [float("nan"), 1, 0]},
        {"size": [10, 0, 4]},
        {"kind": "free"},
        {"sections": [[0.1, 0.6], [0.1, 1], [0.9, 0.7]]},
        {"sections": [[0.1, 0.6], [0.5, 1], [1, 0.8]]},
        {"sections": [[0.3, 1], [0.5, 1], [0.7, 1]]},
        {"sections": [[0.1, 0.1], [0.5, 0.3], [0.9, 0.1]]},
        {"sections": [[0.1, 0.4], [0.5, 1.1], [0.9, 0.5]]},
        {"cavity": "hidden"},
        {"anonymous": True},
    ],
)
def test_invalid_frozen_form_rejected(changes: Record) -> None:
    with pytest.raises(ValueError):
        FormTarget.model_validate(_form(**changes))


@pytest.mark.parametrize(
    ("cavity", "changes"),
    [
        ("none", {"span": 0}),
        ("none", {"ends": [-0.1, 1]}),
        ("none", {"ends": [0.2, 1.2]}),
        ("none", {"diameter": float("inf")}),
        ("none", {"segments": 7}),
        ("none", {"bore": 0.1}),
        ("through", {"ends": [1, 1]}),
        ("through", {"bore": 0.1}),
        ("through", {"ends": [1, 1], "bore": 0.28}),
        ("bowl", {"ends": [1, 1]}),
    ],
)
def test_solid_cannot_replace_cavity_or_hide_invalid_dimensions(
    cavity: str, changes: Record
) -> None:
    target = _target(_form(cavity=cavity))
    draft = {"pieces": [_part(**changes)]}
    original = deepcopy(draft)
    with pytest.raises(ValueError):
        apply_axes(draft, target)
    assert draft == original


def test_structure_binds_exact_core_ids_cavities_and_expanded_branch_counts() -> None:
    plan = {
        "members": [
            dict(id="shaft", tier="core", profile="ring"),
            dict(id="plate", tier="core", profile="basin"),
            dict(id="arm", tier="support", count=3),
            dict(id="brace", tier="support"),
        ]
    }
    forms = [_form(cavity="through"), _form(id="plate", cavity="bowl")]
    raw = {
        "forms": forms,
        "branches": [dict(root="shaft", arms=["arm", "brace"], count=4)],
        "supports": [dict(load="plate", bases=["shaft"])],
    }
    saved = deepcopy(raw)
    Structure.model_validate(raw).bind(plan)
    assert saved == raw
    for change in (
        dict(forms=forms[:1]),
        dict(forms=[*forms, forms[0]]),
        dict(forms=[*forms, _form(id="arm")]),
        dict(forms=[_form(cavity="none"), forms[1]]),
        dict(forms=[forms[0], _form(id="plate", cavity="through")]),
        dict(branches=[dict(root="shaft", arms=["arm", "brace"], count=2)]),
        dict(branches=[dict(root="shaft", arms=["shaft", "arm"], count=4)]),
        dict(supports=[dict(load="plate", bases=["missing"])]),
        dict(supports=[dict(load="plate", bases=["shaft", "shaft"])]),
    ):
        with pytest.raises(ValueError):
            Structure.model_validate({**raw, **change}).bind(plan)
