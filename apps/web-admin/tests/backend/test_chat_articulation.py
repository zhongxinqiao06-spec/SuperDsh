"""以折叠、斜向和柔性节段验证有向链计算，量测仅来自编译后的真实三角面。"""

import json
from copy import deepcopy
from math import atan2, degrees, sqrt

import numpy as np
import pytest

from toolkits.studio_chat.craft_articulation import (
    Articulation,
    chain_evidence,
    chain_report,
    fit_chains,
    validate_chains,
)
from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_joint_probe import Probe
from toolkits.studio_chat.craft_plan import Blueprint
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record


def _task(files: dict[str, bytes]) -> CreativeSession:
    def deny(_: Record) -> Record:
        raise AssertionError("正向装配必须独立于模型执行")

    return CreativeSession("近端固定的三节链", deny, journal=files.__setitem__)


def _fold() -> tuple[Record, Record, Structure]:
    axes = [[1, 0, 0], [0, 1, 0], [-1, 0, 0]]
    centers = [[1, 0, 0], [2, 0.75, 0], [1.5, 1.5, 0]]
    lengths = [2, 1.5, 1]
    sizes = [[2, 0.2, 0.2], [0.2, 1.5, 0.2], [1, 0.2, 0.2]]
    spec = dict(
        width=240,
        height=140,
        camera=dict(eye=[0, 1, 8], target=[0, 0, 0]),
        materials=[dict(id="ink", color="#5577AA")],
        meshes=[dict(id="solid", type="box")],
        objects=[
            dict(
                id=key,
                mesh="solid",
                material="ink",
                position=centers[i],
                scale=[lengths[i], 0.2, 0.2],
                rotation=[0, 0, 90 * i],
            )
            for i, key in enumerate("abc")
        ],
    )
    plan = dict(
        proportions="三根独立的串联节段",
        members=[
            dict(id="a", shape="起始节", tier="core", joint="free"),
            dict(id="b", shape="中段", tier="core", joint="touch", parent="a"),
            dict(id="c", shape="末段", tier="core", joint="touch", parent="b"),
        ],
        joints=[],
        chains=[dict(parts=list("abc"), lengths=lengths, angles=[90, 90], ratios=[0.75, 2 / 3])],
    )
    targets = Structure.model_validate(
        dict(
            forms=[
                dict(
                    id=key,
                    axis=axes[i],
                    size=sizes[i],
                    kind="long",
                    sections="constant",
                    cavity="none",
                )
                for i, key in enumerate("abc")
            ],
            branches=[],
            supports=[],
        )
    )
    return spec, plan, targets


def test_folded_axis_length_differs_from_reach_and_envelope() -> None:
    spec, plan, targets = _fold()
    assert Blueprint.model_validate(plan).chains[0].parts == list("abc")
    targets.bind(plan)
    design = chain_evidence(plan, targets)
    assert design["issues"] == []
    core = measure_core(spec, plan, targets)
    actual = core["articulation"]
    assert not actual["issues"]
    for record in (actual, design):
        row = record["chains"][0]
        assert row["totalLength"] == pytest.approx(4.5)
        assert row["reach"] == pytest.approx(sqrt(3.25))
        assert row["endpoints"][-1][-1] == pytest.approx([1, 1.5, 0])
        assert row["angles"] == pytest.approx([90, 90])
        assert row["ratios"] == pytest.approx([0.75, 2 / 3])
    assert fit_chains(_task({}), spec, plan, targets) is spec
    plan["chains"] = []
    assert chain_report({}, plan, targets) == dict(chains=[], issues=[])


@pytest.mark.parametrize(
    "raw",
    [
        dict(parts=["a"]),
        dict(parts=["a", "a"]),
        dict(parts=["a", "b"], lengths=[1]),
        dict(parts=["a", "b"], angles=[181]),
        dict(parts=["a", "b"], ratios=[0]),
        dict(parts=["a", "b"], lengths=[float("inf"), 1]),
    ],
)
def test_invalid_cardinality_and_values(raw: Record) -> None:
    with pytest.raises(ValueError):
        Articulation.model_validate(raw)


@pytest.mark.parametrize(
    "mode", ["unknown", "array", "alias", "missing", "via", "wrong_end", "duplicate"]
)
def test_chain_requires_unique_declared_neighbor_edges(mode: str) -> None:
    _, plan, _ = _fold()
    if mode == "unknown":
        plan["chains"][0]["parts"][-1] = "no"
    elif mode == "array":
        plan["members"][1]["count"] = 2
    elif mode == "alias":
        plan["members"][1]["tier"] = "detail"
    elif mode in ("missing", "via"):
        plan["members"][1].update(joint="free", parent=None)
        if mode == "via":
            plan["joints"] = [dict(child="b", parent="a", via="c")]
    elif mode == "wrong_end":
        plan["joints"] = [dict(child="b", parent="a", end="end")]
    else:
        plan["chains"].append(dict(parts=list("cba")))
    with pytest.raises(ValueError):
        validate_chains(plan)


def test_oblique_axis_requires_an_explicit_length_and_fits_size_bounds() -> None:
    s, p, t = _fold()
    s["objects"].pop()
    p["members"].pop()
    t.forms.pop()
    p["chains"] = [dict(parts=["a", "b"])]
    t.forms[1].axis = [3, 4, 0]
    t.forms[1].size = [3.16, 4.12, 0.2]
    assert chain_evidence(p, t)["issues"][0]["code"] == "chain_length"
    p["chains"][0].update(lengths=[2, 6])
    assert chain_evidence(p, t)["issues"][0]["code"] == "chain_extent"
    angle = degrees(atan2(4, 3))
    p["chains"][0].update(lengths=[2, 5], angles=[angle])
    s["objects"][1].update(position=[3.5, 2, 0], scale=[5, 0.2, 0.2], rotation=[0, 0, angle])
    assert chain_evidence(p, t)["issues"] == []
    measured = chain_report(s, p, t)
    assert not measured["issues"], measured
    assert measured["chains"][0]["totalLength"] == pytest.approx(7)


def test_design_checks_direction_and_ratio_before_geometry() -> None:
    _, p, t = _fold()
    p["chains"][0].update(angles=[90, 0], ratios=[4 / 3, 2 / 3])
    check = chain_evidence(p, t)
    assert {r["code"] for r in check["issues"]} == {"chain_angles", "chain_ratios"}
    assert all(r["id"] and r["reason"] for r in check["issues"])


def test_shared_segment_cannot_take_two_different_lengths() -> None:
    _, p, t = _fold()
    p["chains"].append(dict(parts=["a", "b"], lengths=[1.8, 1.5]))
    assert chain_evidence(p, t)["issues"][0]["code"] == "chain_length"


def test_two_chains_must_share_a_real_scale_even_when_angles_and_ratios_match() -> None:
    s, p, t = _fold()
    for obj, member, form in list(zip(s["objects"], p["members"], t.forms, strict=True)):
        key = "other_" + obj["id"]
        copy = {
            **obj,
            "id": key,
            "position": (2 * np.asarray(obj["position"]) + [0, 0, 4]).tolist(),
            "scale": (2 * np.asarray(obj["scale"])).tolist(),
        }
        s["objects"].append(copy)
        entry = {**member, "id": key}
        if member.get("parent"):
            entry["parent"] = "other_" + member["parent"]
        p["members"].append(entry)
        t.forms.append(form.model_copy(update=dict(id=key)))
    p["chains"].append(dict(parts=["other_a", "other_b", "other_c"]))
    report = chain_report(s, p, t)
    assert [r["totalLength"] for r in report["chains"]] == pytest.approx([4.5, 9])
    assert report["issues"] and all("统一尺度" in msg for msg in report["issues"])
    assert fit_chains(_task({}), s, p, t) is s


def test_soft_segments_surface_poles_and_frozen_alias() -> None:
    s, p, t = _fold()
    s["meshes"][0].update(type="sphere", segments=16)
    s["objects"][1]["id"] = "renamed"
    p["identity"] = [
        dict(id="a", status="direct", instances=["a"]),
        dict(id="b", status="alias", instances=["renamed"]),
        dict(id="c", status="direct", instances=["c"]),
    ]
    measured = chain_report(s, p, t)
    assert not measured["issues"], measured
    assert measured["chains"][0]["totalLength"] == pytest.approx(4.5)
    s["objects"].pop()
    assert chain_report(s, p, t)["issues"]


def test_intersection_at_middle_does_not_prove_endpoint_attachment() -> None:
    s, p, t = _fold()
    s["objects"][1]["position"] = [1, 0, 0]
    assert np.linalg.norm(Probe(s).vector("a", "b", "body")) < 1e-6
    actual = chain_report(s, p, t)
    assert actual["issues"] and actual["chains"][0]["joints"][0]["offset"] > 1


def test_coincident_centers_on_disjoint_open_end_rings_are_not_contact() -> None:
    s, p, t = _fold()
    s["objects"].pop()
    p["members"].pop()
    t.forms.pop()
    p["chains"] = [dict(parts=["a", "b"])]
    t.forms[1].axis = [1, 0, 0]
    t.forms[1].size = [1.5, 0.1, 0.1]
    s["meshes"] = [
        dict(id=key, type="tube", path=[[0, 0, 0], [length, 0, 0]], radius=radius, caps=False)
        for key, length, radius in (("outer", 2, 0.1), ("inner", 1.5, 0.05))
    ]
    s["objects"][0].update(mesh="outer", position=[0, 0, 0], scale=[1, 1, 1])
    s["objects"][1].update(mesh="inner", position=[2, 0, 0], scale=[1, 1, 1], rotation=[0, 0, 0])
    report = chain_report(s, p, t)
    joint = report["chains"][0]["joints"][0]
    assert report["issues"] and joint["offset"] < 1e-6 and joint["gap"] > 0.04


def test_axis_sign_is_not_lost_when_angle_and_length_match() -> None:
    s, p, t = _fold()
    s["objects"][2]["position"] = [2.5, 1.5, 0]
    s["objects"][2]["rotation"] = [0, 0, 0]
    p["joints"] = [dict(child="c", parent="b", end="start")]
    row = chain_report(s, p, t)["chains"][0]
    assert row["angles"] == pytest.approx([90, 90])
    assert any("有向轴" in msg for msg in row["issues"])


def _misplaced() -> tuple[Record, Record, Structure]:
    s, p, t = _fold()
    s["objects"][1].update(position=[2.1, 0.74, 0], rotation=[0, 0, 82], scale=[1.4, 0.2, 0.2])
    s["objects"][2]["position"] = [1.56, 1.44, 0]
    return s, p, t


def test_recover_angle_length_and_endpoints_without_moving_base() -> None:
    s, p, t = _misplaced()
    original = deepcopy((s, p, t))
    files: dict[str, bytes] = {}
    task = _task(files)
    candidate = fit_chains(task, s, p, t)
    trace = json.loads(files["articulation-fit.json"])
    assert trace["adopted"], trace
    assert (s, p, t) == original and task.calls == 0 and candidate["objects"][0] == s["objects"][0]
    assert candidate["objects"][1]["scale"] == pytest.approx([1.5, 0.2, 0.2])
    measured = chain_report(candidate, p, t)
    assert not measured["issues"]
    assert measured["chains"][0]["lengths"] == pytest.approx([2, 1.5, 1])
    assert fit_chains(task, candidate, p, t) is candidate


def test_rotation_preserves_off_origin_first_anchor_and_real_world_scale() -> None:
    s, p, t = _fold()
    shift = np.array([1.3, -0.5, 0.62])
    for item in s["objects"]:
        item["scale"] = (np.asarray(item["scale"]) * 1.7).tolist()
        item["position"] = (np.asarray(item["position"]) * 1.7 + shift).tolist()
    a = np.deg2rad(7)
    s["objects"][0].update(
        rotation=[0, 0, 7], position=(shift + 1.7 * np.array([np.cos(a), np.sin(a), 0])).tolist()
    )
    files: dict[str, bytes] = {}
    candidate = fit_chains(_task(files), s, p, t)
    measured = chain_report(candidate, p, t)
    assert not measured["issues"], json.loads(files["articulation-fit.json"])
    row = measured["chains"][0]
    assert row["endpoints"][0][0] == pytest.approx(shift, abs=1e-5)
    assert row["totalLength"] == pytest.approx(1.7 * 4.5)


@pytest.mark.parametrize("mode", ["motion", "fork", "seam", "missing", "far", "guard", "blocker"])
def test_conflict_rejects_every_transform(mode: str) -> None:
    s, p, t = _misplaced()
    book = None
    if mode in ("motion", "seam", "fork"):
        s[mode + "s"] = [{}]
    elif mode == "far":
        s["objects"][-1]["position"] = [10, 10, 0]
    elif mode == "missing":
        s["objects"].pop()
    elif mode == "guard":
        book = dict(
            bindings=dict(base=["a"], joint=["b"]),
            counts=dict(a=1, b=1),
            ratios=[dict(left="joint", dim="y", right="base", ref="x", low=0.69, high=0.72)],
        )
    else:
        s["objects"].append(
            {**s["objects"][0], "id": "external", "position": [2, 0.8, 0], "scale": [0.03] * 3}
        )
    original = deepcopy((s, p, t))
    files: dict[str, bytes] = {}
    assert fit_chains(_task(files), s, p, t, book=book) is s
    assert (s, p, t) == original
    if mode == "guard":
        assert "区间" in json.loads(files["articulation-fit.json"])["reason"]
