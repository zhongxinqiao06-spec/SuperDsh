"""多支撑与双端约束的真实网格回归。免模型、独立于任何真实案例。"""

import json
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_multijoint import joint_regressions, joint_report, solve_multi
from toolkits.studio_chat.craft_plan import Blueprint
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import joint_gaps


def _obj(key: str, x: float, y: float, kind: str = "block", **opts: object) -> Record:
    return dict(id=key, position=[x, y, 0], material="ink", mesh=kind, **opts)


def _spec(*objects: Record) -> Record:
    return dict(
        width=240,
        height=140,
        camera=dict(eye=[0, 1, 9], target=[0, 0, 0]),
        meshes=[
            dict(id="block", type="box"),
            dict(id="pole", type="cylinder", segments=12),
            dict(id="rail", type="tube", path=[[-1, 0, 0], [0, 0, 0], [1, 0, 0]], radius=0.08),
            dict(id="ring", type="torus", segments=12, tube=0.1),
        ],
        materials=[dict(id="ink", color="#596d93")],
        objects=list(objects),
    )


def _plan(
    spec: Record, members: list[str], joints: list[Record], hard: dict[str, str] | None = None
) -> Record:
    required = hard or {}
    diagram = Blueprint.model_validate(
        dict(
            proportions="合成约束",
            joints=joints,
            members=[
                dict(
                    id=k,
                    shape="几何体",
                    joint="touch" if k in required else "free",
                    parent=required.get(k),
                )
                for k in members
            ],
        )
    ).model_dump()
    diagram["identity"] = identity_report(diagram, spec)["members"]
    return diagram


def _solve(spec: Record, plan: Record) -> tuple[Record, Record]:
    log: dict[str, bytes] = {}

    def fail(_: Record) -> Record:
        raise AssertionError("不可请求模型")

    task = CreativeSession("测试", fail, journal=log.__setitem__)
    before = deepcopy(spec)
    lens = Lens.model_validate(
        dict(
            title="双支撑",
            concept="接点",
            rect=[100, 80, 1100, 620],
            silhouette="合成",
            form="assembly",
            motion="rigid",
            horizonY=350,
            groundY=620,
            fov=45,
            sky="#111111",
            horizon="#111111",
            fog="#111111",
            extinction=0,
            ambient=0.3,
            sun={"direction": [0, 1, 1]},
            bloom=0,
            ground="solid",
            floorColor="#aaaaaa",
            wave=0,
            reflection=0,
        )
    )
    result = solve_multi(task, lens, plan, spec)
    assert spec == before
    assert identity_report(plan, result) == identity_report(plan, before)
    return result, json.loads(log["multi-fit.json"])


@pytest.mark.parametrize("kind", ["rail", "block", "pole"])
def test_two_distinct_caps_keep_opposite_ends_and_mesh_ownership(kind: str) -> None:
    options: Record = {
        "rail": {},
        "block": {"scale": [2, 0.2, 0.2]},
        "pole": {"scale": [0.2, 2, 0.2], "rotation": [0, 0, -90]},
    }
    spec = _spec(
        _obj("a", -1.67, 0),
        _obj("b", 1.63, 0),
        _obj("rod", 0, 0, kind, **options[kind]),
        _obj("twin", 0, 2, kind, **options[kind]),
    )
    plan = _plan(
        spec,
        ["a", "b", "rod"],
        [dict(child="rod", parent="a", end="start"), dict(child="rod", parent="b", end="end")],
    )
    out, log = _solve(spec, plan)
    assert len(log["before"]["issues"]) == 2
    assert not log["after"]["issues"], log["attempts"]
    assert max(joint_gaps(out, [("rod", "a"), ("rod", "b")])) < 1e-5
    assert out["objects"][3] == spec["objects"][3]
    assert out["meshes"][:4] == spec["meshes"]
    assert joint_regressions(log["after"], log["before"])


def test_via_uses_both_contacts_and_cannot_mask_original_gap() -> None:
    spec = _spec(_obj("left", -1, 0), _obj("right", 1, 0), _obj("link", 0, 0))
    plan = _plan(
        spec,
        ["left", "link", "right"],
        [dict(child="right", parent="left", via="link")],
        {"right": "left"},
    )
    _, log = _solve(spec, plan)
    assert not log["after"]["issues"] and len(log["after"]["contacts"]) == 2
    assert log["gapsBefore"] == log["gapsAfter"] == [1.0]
    missing = deepcopy(spec)
    missing["objects"].pop()
    after = joint_report(plan, missing)
    assert len(after["unverified"]) == 2 and joint_regressions(log["before"], after)


def test_middle_crossing_does_not_prove_end_contact() -> None:
    spec = _spec(_obj("support", 0, 0), _obj("rod", 0, 0, "rail"))
    plan = _plan(
        spec,
        ["support", "rod"],
        [dict(child="rod", parent="support", end="end")],
        {"rod": "support"},
    )
    out, log = _solve(spec, plan)
    assert out is spec and log["gapsBefore"] == [0]
    assert log["before"]["contacts"][0]["gap"] > 0.4
    assert log["after"]["issues"][0]["code"] == "endpoint"


def test_row_direction_preserves_spacing_and_first_contact() -> None:
    spec = _spec(_obj("surface", 0, 0, scale=[8, 1, 1]))
    spec["arrays"] = [_obj("r", -2, 0.75, scale=[0.3, 0.5, 0.4], count=5, step=[1, 0.05, 0])]
    plan = _plan(spec, ["surface", "r"], [], {"r": "surface"})
    out, log = _solve(spec, plan)
    assert log["changed"] and max(log["gapsAfter"]) < 1e-5
    assert out["arrays"][0]["position"] == spec["arrays"][0]["position"]
    assert np.linalg.norm(out["arrays"][0]["step"]) == pytest.approx(np.linalg.norm([1, 0.05, 0]))


def test_collapsed_radial_posts_require_two_measurable_anchors() -> None:
    spec = _spec(
        _obj("seat", 0, 0, "pole", scale=[3, 0.2, 3]),
        _obj("rim", 0, 2.1, "ring", scale=[2.7, 0.6, 2.7]),
    )
    for i in range(6):
        spec["objects"].append(
            _obj(
                "peg" if i == 0 else f"peg.radial.{i}",
                0,
                1.1,
                "pole",
                scale=[0.2, 2, 0.2],
                rotation=[0, 0, i * 60],
            )
        )
    plan = _plan(spec, ["seat", "peg", "rim"], [], {"peg": "seat", "rim": "peg"})
    out, log = _solve(spec, plan)
    assert log["changed"] and max(log["gapsAfter"]) < 1e-5, log["attempts"]
    assert all(r["satisfied"] for r in log["after"]["contacts"])
    assert len({tuple(o["position"]) for o in out["objects"][2:]}) == 6


def test_hard_edge_vetoes_rigid_secondary_snap() -> None:
    spec = _spec(_obj("a", -1, 0), _obj("b", 1.13, 0), _obj("rail", 0, 0, "pole"))
    plan = _plan(
        spec, ["a", "b", "rail"], [dict(child="rail", parent="b", end="body")], {"rail": "a"}
    )
    out, log = _solve(spec, plan)
    assert out is spec and log["gapsAfter"] == [0]
    assert not log["after"]["contacts"][0]["satisfied"]


def test_array_matches_require_unique_correspondence() -> None:
    spec = _spec(_obj("base", 1, -2))
    spec["arrays"] = [
        _obj("a", -2, 0, step=[2, 0, 0], count=3),
        _obj("b", -2, 1, step=[2, 0, 0], count=3),
    ]
    plan = _plan(spec, ["a", "b"], [dict(child="a", parent="b", end="body")])
    report = joint_report(plan, spec)
    assert len(report["contacts"]) == 3 and not report["issues"]
    for group in spec["arrays"]:
        group["step"] = [0.5, 0, 0]
    assert joint_report(plan, spec)["unverified"]
