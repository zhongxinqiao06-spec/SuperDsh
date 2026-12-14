"""合成放样拓扑、单位切线、联动和导出数据一致性。无模型与外部素材。"""

import json
from base64 import b64decode
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_joint_probe import Probe
from toolkits.studio_chat.craft_seam_fusion import fuse_sections, missing_seams
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.interaction_geometry import compile_scene
from toolkits.studio_chat.scene_bridge import bridge_end
from toolkits.studio_chat.scene_geometry import (
    Geometry,
    Scene,
    geometry_cache,
    prepare,
    prepare_rest,
)
from toolkits.studio_chat.scene_material_space import material_frames
from toolkits.studio_chat.scene_occlusion import occlusion_report
from toolkits.studio_chat.surfaces import prepare_surfaces


def _pair(n: int = 11, m: int = 19) -> tuple[Record, Record, Structure]:
    spec = dict(
        width=300,
        height=180,
        camera=dict(eye=[0, 0, 9], target=[0, 0, 0]),
        materials=[dict(id="red", color="#ff4488", opacity=0.75), dict(id="blue", color="#4499ee")],
        meshes=[
            dict(
                id=k,
                type="loft",
                axis=[0, 1, 0],
                segments=count,
                steps=4,
                sections=[[i, 0, 0, 0.6, 0.4] for i in range(4)],
            )
            for k, count in [("a", n), ("b", m)]
        ],
        objects=[
            dict(id="one", mesh="a", position=[-3, 0, 0], material="red"),
            dict(id="two", mesh="b", position=[0, 0, 0], material="blue"),
        ],
    )
    plan = dict(
        proportions="连续两段",
        joints=[],
        members=[
            dict(id="one", shape="左段", joint="free", tier="core", profile="volume", show=True),
            dict(
                id="two",
                shape="右段",
                parent="one",
                joint="touch",
                tier="core",
                profile="volume",
                show=True,
                continuous=True,
            ),
        ],
    )
    target = Structure.model_validate(
        dict(
            forms=[
                dict(
                    id=k,
                    kind="long",
                    cavity="none",
                    size=[3, 1.2, 0.8],
                    axis=[1, 0, 0],
                    sections=[[0.1, 1], [0.5, 1], [0.9, 1]],
                )
                for k in ("one", "two")
            ],
            branches=[],
            supports=[],
        )
    )
    return spec, plan, target


def _no_network(_: Record) -> Record:
    raise AssertionError("接缝不应发出模型请求")


def _run(s: Record, p: Record, t: Structure) -> tuple[Record, Record]:
    saved: dict[str, bytes] = {}
    task = CreativeSession("双段连续曲面", _no_network, journal=saved.__setitem__)
    result = fuse_sections(task, s, p, t)
    assert not task.calls
    return result, json.loads(saved.get("seam-fusion.json", b"{}"))


def _join() -> Record:
    return dict(left="one", leftEnd="end", right="two", rightEnd="start")


@pytest.mark.parametrize("shared", [False, True])
def test_welded_grid_maps_one_material_frame_without_losing_picking_ids(shared: bool) -> None:
    spec, _, _ = _pair()
    for m in spec["materials"]:
        m["surface"] = dict(kind="grid", repeat=[5, 3], color="#77abff")
    if shared:
        spec["objects"][1]["material"] = "red"
    spec["seams"] = [_join()]
    scene, geo = prepare_rest(spec)
    mapping = material_frames(scene, geo)
    assert (mapping[0] == mapping[1]) == shared
    layer = prepare_surfaces(scene, geo)[0]
    assert (layer.objects[0] == layer.objects[1]) == shared
    result = compile_scene(spec, (300, 180))
    data = np.frombuffer(b64decode(str(result["vertices"])), "<f4").reshape(-1, 9)
    a, b = (data[data[:, 8] == i] for i in (0, 1))
    common = set(map(tuple, a[:, :3])) & set(map(tuple, b[:, :3]))
    assert common
    if shared:
        for point in common:
            left = a[(a[:, :3] == point).all(axis=1), 6:8]
            right = b[(b[:, :3] == point).all(axis=1), 6:8]
            assert np.min(np.max(abs(left[:, None] - right), axis=2)) < 1e-5


def test_welded_band_uses_whole_height_of_connected_domain() -> None:
    """两段连续竖杆共享同一条分色带，接缝在整段高度中点。"""
    spec, _, _ = _pair()
    spec["seams"] = [_join()]
    spec["materials"][0]["surface"] = dict(kind="band", color="#1133ff", span=[0.4, 0.6])
    for i, mesh in enumerate(spec["meshes"]):
        mesh.update(axis=[1, 0, 0], sections=[[0, y, 0, 0.6, 0.4] for y in range(4)])
        spec["objects"][i].update(material="red", position=[0, i * 3, 0])
    scene, geo = prepare_rest(spec)
    layer = prepare_surfaces(scene, geo)[0]
    assert layer.objects[0] == layer.objects[1]
    assert np.ptp(layer.extent[layer.objects[0]]) == pytest.approx(6)
    world = compile_scene(spec, (300, 180))
    data = np.frombuffer(b64decode(str(world["vertices"])), "<f4").reshape(-1, 9)
    np.testing.assert_allclose(data[:, 7], data[:, 1] / 6, atol=1e-6)


def _check_shell(mesh: Geometry, n: int) -> None:
    vertices, idx = np.unique(mesh.triangles.reshape(-1, 3), axis=0, return_inverse=True)
    ids = idx.reshape(-1, 3)
    edges = np.stack((ids, np.roll(ids, -1, axis=1)), axis=2).reshape(-1, 2)
    _, rev, cnt = np.unique(np.sort(edges, axis=1), axis=0, return_inverse=True, return_counts=True)
    assert (cnt == 2).all()
    assert not np.bincount(rev.ravel(), weights=np.where(edges[:, 0] < edges[:, 1], 1, -1)).any()
    assert len(vertices) - len(cnt) + len(ids) == 2
    common = set(ids[mesh.owner == 0].flat) & set(ids[mesh.owner == 1].flat)
    assert len(common) == n
    for i in common:
        normals = mesh.normals[ids == i]
        assert np.all(normals == normals[0])
        assert np.linalg.norm(normals[0]) == pytest.approx(1.0, abs=1e-5)
    cross = np.cross(
        mesh.triangles[:, 1] - mesh.triangles[:, 0], mesh.triangles[:, 2] - mesh.triangles[:, 0]
    )
    assert (np.sum(cross * mesh.normals.mean(axis=1), axis=1) > 0).all()


@pytest.mark.parametrize("n,m", [(12, 12), (11, 19), (19, 11), (32, 47), (14, 8)])
def test_shared_ring_is_closed_smooth_and_keeps_ownership(n: int, m: int) -> None:
    s, p, t = _pair(n, m)
    backup = deepcopy((s, p, t))
    assert missing_seams(s, p)
    result, proof = _run(s, p, t)
    assert proof["adopted"] and not missing_seams(result, p)
    assert backup == (s, p, t)
    assert result["meshes"] == s["meshes"] and result["objects"] == s["objects"]
    assert proof["after"]["faces"] < proof["before"]["faces"]
    _, mesh = prepare_rest(result)
    _check_shell(mesh, min(n, m))
    assert np.all(np.bincount(mesh.owner) < np.bincount(prepare_rest(s)[1].owner))
    assert _run(result, p, t) == (result, {})
    seen = occlusion_report(result, {"one", "two"})["objects"]
    assert {r["id"] for r in seen if r["visible"]} == {"one", "two"}


@pytest.mark.parametrize("reverse", [(0,), (1,), (0, 1)])
def test_same_end_matching_tips_and_negative_axes(reverse: tuple[int, ...]) -> None:
    s, p, t = _pair()
    for side in reverse:
        s["meshes"][side]["sections"].reverse()
    for side in range(2):
        opposite = 0 if side == 0 else -1
        index = -1 - opposite if side in reverse else opposite
        s["meshes"][side]["sections"][index][3:] = [0.0, 0.0]
    s["seams"] = [
        dict(
            left="one",
            leftEnd="start" if 0 in reverse else "end",
            right="two",
            rightEnd="end" if 1 in reverse else "start",
        )
    ]
    assert not missing_seams(s, p)
    _check_shell(prepare_rest(s)[1], 11)


def test_transformed_nonuniform_instances_have_coincident_tangent_directions() -> None:
    s, _, _ = _pair(12, 18)
    s["seams"] = [_join()]
    for i, o in enumerate(s["objects"]):
        o.update(rotation=[0, 0, 90], scale=[2.0, 1.5, 1.2], position=[0.0, float((i - 1) * 6), 0])
        for r in s["meshes"][i]["sections"]:
            r[3] += r[0] * 0.05 if i else (3.0 - r[0]) * 0.1
    mesh = prepare_rest(s)[1]
    _check_shell(mesh, 12)
    rings = np.unique(mesh.triangles.reshape(-1, 3), axis=0)
    ends = [rings[np.isclose(rings[:, 1], u)] for u in (-0.5, 0, 0.5)]
    assert all(len(r) == 12 for r in ends)
    for shared in ends[1]:
        before, after = (r[np.argmin(np.linalg.norm(r - shared, axis=1))] for r in ends[::2])
        assert np.linalg.norm(before + after - 2 * shared) < 1e-5


@pytest.mark.parametrize("kind", ["rigid", "wave"])
def test_motion_and_export_use_the_same_ring(kind: str) -> None:
    s, p, t = _pair(14, 20)
    motion: Record = dict(type=kind, objects=["one", "two"], period=2.0, angle=15.0)
    if kind == "wave":
        motion.update(start=[-3, 0, 0], end=[3, 0, 0], direction=[0, 1, 0])
    s["motions"] = [motion]
    joined, _ = _run(s, p, t)
    rest = prepare_rest(joined)[1]
    for time in (0.25, 0.8):
        animated = prepare({**joined, "time": time})[1]
        assert not np.array_equal(animated.triangles, rest.triangles)
        _check_shell(animated, 14)
    package = compile_scene(joined, (300, 180))
    vertices = np.frombuffer(b64decode(str(package["vertices"])), dtype="<f4").reshape(-1, 9)
    faces = np.frombuffer(b64decode(str(package["indices"])), dtype="<u4").reshape(-1, 3)
    assert np.array_equal(vertices[faces][:, :, :3], rest.triangles)
    assert np.array_equal(vertices[faces][:, :, 3:6], rest.normals)
    assert np.array_equal(vertices[faces][:, 0, 8], rest.owner)


@pytest.mark.parametrize(
    "kind",
    [
        "independent",
        "hinge",
        "disabled",
        "nonsmooth",
        "repeated",
        "shared",
        "ambiguous",
        "clearance",
        "missing",
    ],
)
def test_untouchable_cases_keep_the_original(kind: str) -> None:
    s, p, t = _pair()
    item = p["members"][1]
    item.pop("continuous")
    if kind == "hinge":
        item["shape"] = "活动件，非连续过渡"
    elif kind == "disabled":
        item.update(continuous=False, shape="同轴连续")
    elif kind != "independent":
        item.update(continuous=True)
        match kind:
            case "nonsmooth":
                s["objects"][1]["position"][1] = 2
            case "repeated":
                item["count"] = 2
            case "shared":
                s["objects"].append({**s["objects"][0], "id": "other"})
            case "ambiguous":
                s["meshes"].append({**s["meshes"][1], "id": "extra"})
                s["objects"].append({**s["objects"][1], "mesh": "extra", "id": "other"})
                p["members"].append({**item, "id": "other"})
            case "clearance":
                item["joint"] = "clearance"
            case "missing":
                s["objects"].pop()
    assert _run(s, p, t)[0] is s
    assert bool(missing_seams(s, p)) == bool(item.get("continuous"))


@pytest.mark.parametrize(
    "reason",
    [
        "motion",
        "follower",
        "duplicate",
        "same",
        "bad_end",
        "fork",
        "gap",
        "tipped",
        "open",
        "coarse",
        "unrelated",
        "thin",
        "shape",
        "turn",
        "limit",
    ],
)
def test_invalid_declarative_seams_rejected_before_display(reason: str) -> None:
    s, _, _ = _pair()
    s["seams"] = [_join()]
    motion = dict(type="rigid", objects=["one"], period=2, angle=12)
    match reason:
        case "motion":
            s["motions"] = [motion]
        case "follower":
            s["motions"] = [
                {
                    **motion,
                    "type": "wave",
                    "start": [0, 0, 0],
                    "end": [3, 0, 0],
                    "direction": [0, 1, 0],
                    "followers": [dict(id="two", anchor=[0, 0, 0])],
                }
            ]
        case "duplicate":
            s["seams"] *= 2
        case "same":
            s["seams"][0]["right"] = "one"
        case "bad_end":
            s["seams"][0]["leftEnd"] = "body"
        case "fork":
            s["seams"].append({**_join(), "rightEnd": "end"})
        case "gap":
            s["objects"][0]["position"][0] -= 3
        case "tipped":
            s["meshes"][0]["sections"][-1][3:] = [0, 0]
        case "open":
            s["meshes"][1]["caps"] = False
        case "coarse":
            s["meshes"][1]["steps"] = 1
        case "unrelated":
            s["seams"][0]["right"] = "extra"
        case "thin":
            s["meshes"][0]["sections"][-1][3:] = [0.05, 0.04]
        case "shape":
            s["meshes"][1] = dict(id="b", type="box")
        case "turn":
            s["objects"][1]["rotation"] = [0, 90, 0]
        case "limit":
            s["seams"] *= 13
    with pytest.raises(ValueError):
        prepare_rest(s)


def test_template_cache_cannot_mutate_or_rebind_sibling_instances() -> None:
    s, _, _ = _pair()
    original = deepcopy(s)
    with geometry_cache():
        plain = prepare_rest(s)[1]
        fused = {**s, "seams": [_join()]}
        changed = prepare_rest(fused)[1]
        changed.triangles[:] = 0
        fresh = prepare_rest(fused)[1]
        _check_shell(fresh, 11)
        reordered = prepare_rest({**fused, "objects": s["objects"][::-1]})[1]
        assert np.array_equal(
            reordered.triangles[reordered.owner == 1], fresh.triangles[fresh.owner == 0]
        )
        assert np.array_equal(plain.triangles, prepare_rest(s)[1].triangles)
        assert s == original and "seams" not in Scene.model_validate(s).model_dump()
        s["objects"][1]["position"][1] = 1
        with pytest.raises(ValueError):
            prepare_rest(fused)


def test_endpoint_measurement_uses_actual_shared_ring_and_untouched_remote_cap() -> None:
    s, p, t = _pair()
    p["joints"] = [dict(child="two", parent="one", end="start")]
    merged, record = _run(s, p, t)
    assert record["adopted"]
    probe = Probe(merged)
    assert np.linalg.norm(probe.vector("two", "one", "start")) < 1e-6
    assert np.linalg.norm(probe.vector("two", "one", "end")) == pytest.approx(3.0)
    assert np.linalg.norm(probe.vector("one", "two", "end")) < 1e-6
    assert np.linalg.norm(probe.vector("one", "two", "start")) == pytest.approx(3.0)
    with pytest.raises(ValueError, match="共享接缝"):
        bridge_end(merged, "one", "two")


def test_angle_sampling_degradation_rolls_back_and_keeps_continuity_veto() -> None:
    s, p, t = _pair(12, 9)
    updated, receipt = _run(s, p, t)
    assert updated is s and not receipt["adopted"] and missing_seams(s, p)
