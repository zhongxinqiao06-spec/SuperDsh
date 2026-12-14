"""显式共根仅在同一世界坐标同时测得各枝近端和根件时成立。"""

import json
from copy import deepcopy
from math import cos, radians, sin

import pytest

from toolkits.studio_chat.craft_load_probe import probe_load
from toolkits.studio_chat.creative_session import Record


def _item(
    key: str, point: list[float], scale: list[float], mesh: str = "block", angle: float = 0.0
) -> Record:
    return dict(
        id=key, mesh=mesh, material="ink", position=point, scale=scale, rotation=[0, 0, angle]
    )


def _scene(*items: Record) -> Record:
    return dict(
        width=240,
        height=140,
        camera=dict(eye=[0, 1, 9], target=[0, 0, 0]),
        materials=[dict(id="ink", color="#A38872")],
        meshes=[
            dict(id="block", type="box"),
            dict(id="post", type="cylinder", segments=16),
            dict(id="hub", type="sphere", segments=16),
            dict(id="hoop", type="torus", tube=0.06, segments=16),
            dict(
                id="curve", type="tube", path=[[0, 0, 0], [0.9, 0.1, 0], [2, 0.4, 0]], radius=0.07
            ),
        ],
        objects=list(items),
    )


def _report(spec: Record, **options: object) -> Record:
    prior = deepcopy(spec)
    ids = [i["id"] for i in spec["objects"]]
    goals = dict(root="base", arms=ids[1:], count=len(ids) - 1, **options)
    result = probe_load(spec, {key: [key] for key in ids}, [goals], [])
    assert spec == prior
    json.dumps(result, allow_nan=False)
    return result["branches"][0]


def _fork(scale: float = 1.0, shift: float = 0.0) -> Record:
    return _scene(
        _item("base", [shift, 0, 0], [0.6 * scale] * 3),
        _item("one", [shift - scale, 0, 0], [2 * scale, 0.16 * scale, 0.16 * scale]),
        _item("two", [shift + scale, 0, 0], [2 * scale, 0.16 * scale, 0.16 * scale]),
    )


@pytest.mark.parametrize(("scale", "offset"), [(1, 0), (0.02, 2), (100, -120)])
def test_actual_common_end_inside_the_same_solid(scale: float, offset: float) -> None:
    result = _report(_fork(scale, offset), sharedRoot=True, opposedAxis="x")
    assert not result["issues"]
    witness = result["junction"]
    assert witness["verified"] and witness["root"] == "base"
    assert witness["point"] == pytest.approx([offset, 0, 0], abs=1e-5)
    assert witness["rootSurfaceGap"] == pytest.approx(0.3 * scale, rel=1e-4)
    assert [r["end"] for r in witness["checks"]] == ["end", "start"]
    assert all(r["gap"] <= r["tolerance"] for r in witness["checks"])


def test_distinct_root_positions_preserve_legacy_support_and_opposed_arms() -> None:
    spec = _fork()
    spec["objects"][1]["position"][0] = -1.2
    spec["objects"][2]["position"][0] = 1.2
    original = _report(spec, opposedAxis="x")
    assert not original["issues"] and "junction" not in original
    assert _report(spec, sharedRoot=False, opposedAxis="x") == original
    result = _report(spec, sharedRoot=True, opposedAxis="x")
    assert result["issues"] and result["junction"]["separationLowerBound"] > 0.3


@pytest.mark.parametrize(("offset", "passes"), [(0.07, False), (0.03, True)])
def test_diagonal_caps_with_overlapping_bounds_still_require_actual_surface_proof(
    offset: float, passes: bool
) -> None:
    scene = _scene(
        _item("base", [0, 0, 0], [0.5] * 3),
        _item("up", [-offset, 1, -offset], [0.16, 2, 0.16], "post"),
        _item("down", [offset, -1, offset], [0.16, 2, 0.16], "post"),
    )
    assert not _report(scene)["issues"]
    result = _report(scene, sharedRoot=True)
    assert "separationLowerBound" not in result["junction"]
    assert result["junction"]["verified"] is passes
    assert bool(result["issues"]) != passes


def test_shared_end_in_hole_of_ring_is_not_embedded_in_the_root() -> None:
    spec = _fork()
    spec["objects"][0] = _item("base", [0, 0, 0], [0.7] * 3, "hoop")
    assert not _report(spec)["issues"]
    result = _report(spec, sharedRoot=True)
    assert result["issues"] and not result["junction"]["verified"]
    assert result["junction"]["rootSurfaceGap"] > 0.2
    assert all(r["gap"] < 1e-6 for r in result["junction"]["checks"])


def test_contact_with_root_farther_along_two_arms_does_not_prove_a_shared_attachment() -> None:
    spec = _scene(_item("base", [0, 0.3, 0], [2, 0.05, 0.5]))
    for i, angle in enumerate((60, 120)):
        p = [cos(radians(angle)), sin(radians(angle)), 0]
        spec["objects"].append(_item(f"wing{i}", p, [2, 0.04, 0.04], angle=angle))
    assert not _report(spec)["issues"]
    result = _report(spec, sharedRoot=True)
    assert result["issues"] and not result["junction"]["verified"]


def test_curved_fan_with_real_shared_caps_and_reversed_input_order() -> None:
    scene = _scene(
        _item("base", [0, 0, 0], [0.6] * 3, "hub"),
        *(_item(f"leaf{i}", [0, 0, 0], [1] * 3, "curve", i * 120) for i in range(3)),
    )
    first = _report(scene, sharedRoot=True)
    assert not first["issues"] and first["junction"]["verified"]
    scene["objects"][1:] = scene["objects"][:0:-1]
    assert _report(scene, sharedRoot=True)["junction"] == first["junction"]


def test_distinct_expanded_root_instances_cannot_share_a_junction() -> None:
    scene = _fork()
    scene["objects"].append(_item("sibling", [0, 0, 0], [0.6] * 3))
    report = probe_load(
        scene,
        {"root": ["base", "sibling"], "leaves": ["one", "two"]},
        [dict(root="root", arms=["leaves"], count=2, sharedRoot=True)],
        [],
    )
    assert any("唯一根实例" in msg for msg in report["issues"])


def test_no_acceptance_if_a_required_arm_was_lost_or_unattached() -> None:
    scene = _fork()
    scene["objects"][2]["position"][0] = 2.5
    result = _report(scene, sharedRoot=True)
    assert result["issues"] and not result.get("junction", {}).get("verified")
    scene["objects"].pop()
    assert _report(scene, sharedRoot=True)["issues"]


@pytest.mark.parametrize("invalid", [None, 0, 1, "true", []])
def test_nonboolean_flag_does_not_fall_back_to_the_legacy_rule(invalid: object) -> None:
    assert any("布尔" in issue for issue in _report(_fork(), sharedRoot=invalid)["issues"])
