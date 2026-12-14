"""合成旋转体的离线补件测试，验证方位、世界空间姿态与回退证据。"""

import json
from copy import deepcopy
from math import cos, radians, sin

import numpy as np
import pytest

from toolkits.studio_chat.craft_spatial import refine_ring, spatial_refine
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest
from toolkits.studio_chat.scene_radial import RadialFit, Ring, array_evidence, dimensions


def _scene(angles: list[float]) -> Record:
    parts = [
        {"id": "core", "position": [0, 0, 0], "scale": [0.6, 0.6, 0.6]},
        {"id": "post", "position": [0, -1.6, -0.6], "scale": [0.2, 3.2, 0.3]},
    ]
    for i, angle in enumerate(angles):
        a = radians(angle)
        parts.append(
            {
                "id": f"p{i}",
                "rotation": [0, 0, angle],
                "position": [1.2 * cos(a), 1.2 * sin(a), 0],
                "scale": [2, 0.3, 0.1],
            }
        )
    return {
        "width": 480,
        "height": 280,
        "camera": {"eye": [0, 0, 10], "target": [0, 0, 0], "fov": 48},
        "materials": [{"id": "shade", "color": "#668855"}],
        "meshes": [{"id": "mesh", "type": "box"}],
        "objects": [{**o, "mesh": "mesh", "material": "shade"} for o in parts],
    }


def _ring(count: int = 4) -> Ring:
    return Ring(center="core", axis="z", count=count, rows=[["p0", "p1", "p2"]])


def test_overlapping_sectors_are_repaired_and_visible() -> None:
    scene = _scene([0, 0, 90])
    original = deepcopy(scene)
    result, log = refine_ring(scene, _ring(), set())
    assert log["before"]["stats"][0]["distinct"] == 2
    assert log["changed"] and result != scene and scene == original
    final = log["after"]
    assert final["regular"] and len(final["front"]) == 4
    assert final["stats"][0]["distinct"] == 4
    assert final["stats"][0]["maxStepError"] == 0
    assert len(prepare_rest(result)[0].objects) == 6
    assert result["objects"][:2] == scene["objects"][:2]
    assert result["meshes"] == scene["meshes"]
    assert refine_ring(result, _ring(), set())[0] is result


def test_two_rows_keep_angular_offset_and_identity() -> None:
    scene = _scene([0, 120, 240, 10, 130])
    ring = _ring(3).model_copy(update={"rows": [["p0", "p1", "p2"], ["p3", "p4"]]})
    proposal, next_ring, _ = RadialFit(scene, ring).candidate(False)
    stat = RadialFit(proposal, next_ring).measure()
    assert stat["regular"] and stat["stats"][1]["angles"] == [10, 130, 250]
    assert stat["rows"][0] == ring.rows[0]


def test_local_axis_respects_world_rotation_and_scale() -> None:
    scene = _scene([0])
    twist = [42.0, 15.0, -34.0]
    scene["objects"][0]["rotation"] = twist
    matrix = _rotation(twist)
    scene["objects"][2].update(position=(matrix @ np.array([1.2, 0, 0])).tolist(), rotation=twist)
    ring = Ring(center="core", axis="localZ", count=5, rows=[["p0"]])
    sample = RadialFit(scene, ring)
    proposal, next_ring, scale = sample.candidate(False)
    stat = RadialFit(proposal, next_ring).measure()
    assert stat["regular"] and stat["stats"][0]["distinct"] == 5 and scale == 1
    assert np.allclose(stat["normal"], matrix[:, 2], atol=1e-5)
    for part in proposal["objects"][2:]:
        assert np.allclose(_rotation(part["rotation"])[:, 0] * 1.2, part["position"], atol=1e-5)


def test_plane_alignment_corrects_wrong_local_axis_and_preserves_edge_pair() -> None:
    scene = _scene([0, 90, 180, 270, 30, -30])
    scene["objects"][0]["rotation"] = [90, 0, 0]
    ring = Ring(
        center="core", axis="localZ", count=4, rows=[["p0", "p1", "p2", "p3"], ["p4", "p5"]]
    )
    fit = RadialFit(scene, ring)
    report = fit.measure()
    assert np.allclose(report["normal"], [0, 0, 1])
    assert np.allclose(report["declaredNormal"], [0, -1, 0])
    assert [s["distinct"] for s in report["stats"]] == [4, 1, 1]
    proposed, full, _ = fit.candidate(False)
    after = RadialFit(proposed, full).measure()
    assert after["regular"] and [s["distinct"] for s in after["stats"]] == [4, 4, 4]
    assert len(array_evidence(dimensions(proposed))) == 2


@pytest.mark.parametrize(
    "angles,distinct",
    [([0.0, 0.0], 0), ([0.0, 90.0, 180.0, 270.0], 4), ([0.0, 0.0, 120.0, 240.0], 3)],
)
def test_existing_arrays_have_independent_plane_diagnostics(
    angles: list[float], distinct: int
) -> None:
    scene = _scene(angles)
    for i, obj in enumerate(scene["objects"][3:], start=1):
        obj["id"] = f"p0.radial.{i}"
    report = array_evidence(dimensions(scene))
    assert len(report) == 1 and report[0]["instances"] == len(angles)
    assert report[0].get("distinct", 0) == distinct


def test_collinear_overlap_is_not_invented_as_a_plane() -> None:
    scene = _scene([90, 270, 90])
    with pytest.raises(ValueError, match="穿轴"):
        RadialFit(scene, Ring(center="core", axis="y", count=3, rows=[["p0", "p1", "p2"]]))


@pytest.mark.parametrize(
    "group", [[], ["p0", "missing"], ["core"], ["p0", "p0"], ["p0", "p1", "p2", "p3"]]
)
def test_untrusted_instance_sets_fail_closed(group: list[str]) -> None:
    with pytest.raises(ValueError):
        RadialFit(_scene([0, 30, 90, 120]), _ring(3).model_copy(update={"rows": [group]}))


def test_rotor_whose_support_is_too_short_is_not_accepted() -> None:
    scene = _scene([0, 0, 0])
    scene["objects"][1].update(position=[0, -0.2, -0.5], scale=[0.2, 0.3, 0.1])
    result, log = refine_ring(scene, _ring(), set())
    assert result is scene and all("承载" in d["reason"] for d in log["trials"])


@pytest.mark.parametrize("budget,valid", [(14, True), (15, True), (32, False)])
def test_bounded_spatial_review(budget: int, valid: bool) -> None:
    logs: dict[str, bytes] = {}
    source = _scene([0, 0, 90])

    def send(_: dict[str, object]) -> dict[str, object]:
        answer = {"rings": [_ring().model_dump()]} if valid else {"unknown": "invalid"}
        return {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}],
        }

    task = CreativeSession("等间隔重复结构", send, journal=logs.__setitem__, budget=budget)
    updated = spatial_refine(task, {"members": [{"id": "core", "show": True}]}, source)
    assert task.calls == int(budget >= 15)
    assert json.loads(logs["spatial.json"])["changed"] == (valid and budget >= 15)
    assert (updated != source) == (valid and budget >= 15)
