"""纯 CPU 共根连续体。独立数边、检验法线和核心件身份，不能以声明字段冒充真实融合。"""

import json
from base64 import b64decode
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_branch_surface import fuse_branches, missing_branch_surfaces
from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_joint_probe import Probe
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.interaction_geometry import compile_scene
from toolkits.studio_chat.scene_bridge import bridge_end
from toolkits.studio_chat.scene_fork_intersection import check_pairs
from toolkits.studio_chat.scene_geometry import (
    Geometry,
    Scene,
    geometry_cache,
    prepare,
    prepare_rest,
)


def _sample(
    ends: tuple[tuple[float, float, float], ...] = ((0, -2, 0), (-1.6, 1.2, 0), (1.6, 1.2, 0)),
) -> tuple[Record, Record, Structure]:
    names = list("abcd"[: len(ends)])
    meshes: list[Record] = []
    forms: list[Record] = []
    members: list[Record] = []
    for i, name in enumerate(names):
        delta = np.asarray(ends[i], dtype=float)
        axis = delta / np.linalg.norm(delta)
        order = range(4, -1, -1) if i % 2 == 0 else range(5)
        meshes.append(
            dict(
                id=name,
                type="loft",
                segments=12 + 4 * i,
                steps=3,
                sections=[[*(delta * j / 4).tolist(), 0.18, 0.18] for j in order],
            )
        )
        forms.append(
            dict(
                id=name,
                kind="long",
                cavity="none",
                size=(abs(delta) + 0.36 * np.sqrt(1 - axis**2)).tolist(),
                axis=axis.tolist(),
                sections=[[0.1, 1], [0.5, 1], [0.9, 1]],
            )
        )
        member: Record = dict(
            id=name, shape="实心放样", tier="core", profile="volume", joint="free", show=True
        )
        if i:
            member.update(parent="a", joint="touch")
        members.append(member)
    spec = dict(
        width=300,
        height=180,
        camera=dict(eye=[0, 0, 9], target=[0, 0, 0]),
        materials=[dict(id="m", color="#4499ee")],
        meshes=meshes,
        objects=[dict(id=k, mesh=k, position=[0, 0, 0], material="m") for k in names],
    )
    plan = dict(proportions="同根", members=members, joints=[])
    branch = dict(root="a", arms=names[1:], count=len(names) - 1, sharedRoot=True, fused=True)
    target = Structure.model_validate(dict(forms=forms, branches=[branch], supports=[]))
    return spec, plan, target


def _forbidden(_: Record) -> Record:
    raise AssertionError("局部曲面不应请求模型")


def _run(s: Record, p: Record, t: Structure) -> tuple[Record, Record]:
    saved: dict[str, bytes] = {}
    task = CreativeSession("共根", _forbidden, journal=saved.__setitem__)
    result = fuse_branches(task, s, p, t)
    assert not task.calls
    return result, json.loads(saved.get("branch-surface.json", b"{}"))


def test_angular_conflict_returns_measured_feedback_and_preserves_design() -> None:
    s, p, t = _sample(((0, -2, 0), (1.6, 1.2, 0), (1.61, 1.21, 0)))
    saved: dict[str, bytes] = {}
    issues: list[str] = []
    task = CreativeSession("共享接点", _forbidden, journal=saved.__setitem__)
    assert fuse_branches(task, s, p, t, diagnostics=issues) is s
    assert len(issues) == 1 and "实测" in issues[0] and "°" in issues[0]
    assert issues[0] == json.loads(saved["branch-surface.json"])["reason"]


def _check_shell(mesh: Geometry, count: int) -> None:
    vertices, idx = np.unique(mesh.triangles.reshape(-1, 3), axis=0, return_inverse=True)
    ids = idx.reshape(-1, 3)
    edges = np.stack((ids, np.roll(ids, -1, axis=1)), axis=2).reshape(-1, 2)
    _, inverse, cnt = np.unique(
        np.sort(edges, axis=1), axis=0, return_inverse=True, return_counts=True
    )
    assert (cnt == 2).all()
    assert not np.bincount(inverse.ravel(), weights=np.sign(edges[:, 0] - edges[:, 1])).any()
    assert len(vertices) - len(cnt) + len(ids) == 2
    for i in range(count):
        shared = set(ids[mesh.owner == i].flat) & set(ids[mesh.owner != i].flat)
        assert len(shared) >= 3
        for j in shared:
            assert len(np.unique(mesh.normals[ids == j], axis=0)) == 1


@pytest.mark.parametrize(
    "ends",
    [
        ((0, -2, 0), (-1.6, 1.2, 0), (1.6, 1.2, 0)),
        ((0, -2, 0), (-2, 0, 0), (2, 0, 0)),
        ((0, -2, 0), (-1.6, 0.8, -1), (1.6, 0.8, -1), (0, 0.8, 1.8)),
    ],
)
def test_verified_fork(ends: tuple[tuple[float, float, float], ...]) -> None:
    spec, plan, target = _sample(ends)
    original = deepcopy(spec)
    assert "forks" not in Scene.model_validate(spec).model_dump()
    result, proof = _run(spec, plan, target)
    assert proof["adopted"], proof
    assert spec == original
    assert not missing_branch_surfaces(result, plan, target)
    assert proof["after"]["faces"] <= proof["before"]["faces"]
    _check_shell(prepare_rest(result)[1], len(ends))
    check = measure_core(result, plan, target)
    assert not check["issues"]
    assert check["load"]["branches"][0]["junction"]["verified"]
    probe = Probe(result)
    assert np.linalg.norm(probe.vector("b", "a", "start")) == 0
    assert np.linalg.norm(probe.vector("b", "a", "end")) > 1
    with pytest.raises(ValueError, match="共享接缝"):
        bridge_end(result, "b", "a")


def test_only_declared_solid_direct_fork_can_be_compiled() -> None:
    s, p, t = _sample()
    assert missing_branch_surfaces(s, p, t)
    candidate = _run(s, p, t)[0]
    assert _run(candidate, p, t) == (candidate, {})
    assert missing_branch_surfaces({**candidate, "forks": []}, p, t)
    t.branches[0].fused = False
    assert _run(s, p, t) == (s, {})
    assert missing_branch_surfaces(candidate, p, t)
    assert "fused" not in t.model_dump()["branches"][0]
    t.branches[0].fused = True
    t.branches[0].sharedRoot = False
    with pytest.raises(ValueError, match="fused"):
        t.bind(p)
    t.branches[0].sharedRoot = True
    t.forms[1].cavity = "through"
    with pytest.raises(ValueError, match="fused"):
        t.bind(p)


@pytest.mark.parametrize(
    "second,overlap",
    [
        ([[0, 0, 0], [-1, 0, 0], [0, -1, 0]], False),
        ([[0, 0, 0], [0.4, 0.2, 1], [0.4, 0.2, -1]], True),
        ([[0.2, 0.2, 0], [0.3, 0.2, 0], [0.2, 0.3, 0]], True),
        ([[0.8, 0.8, 0], [0.9, 0.8, 0], [0.8, 0.9, 0]], False),
        ([[1, 0, 0], [0, 0, 0], [0.3, 0.3, 0]], True),
        ([[1, 0, 0], [0, 0, 0], [0.3, -0.3, 0]], False),
    ],
)
def test_bend_intersection_handles_shared_edges_and_vertices(
    second: list[list[float]], overlap: bool
) -> None:
    f = np.array([[[0, 0, 0], [1, 0, 0], [0, 1, 0]], second], dtype=float)
    vertices, ids = np.unique(f.reshape(-1, 3), axis=0, return_inverse=True)
    n = np.cross(f[:, 1] - f[:, 0], f[:, 2] - f[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True)
    if overlap:
        with pytest.raises(ValueError, match="自交|折叠"):
            check_pairs(vertices, ids.reshape(-1, 3), n)
    else:
        check_pairs(vertices, ids.reshape(-1, 3), n)


@pytest.mark.parametrize(
    "kind", ["tip", "angle", "gap", "steps", "motion", "fold", "wrong_mesh", "too_thick"]
)
def test_failed_candidate_preserves_original(kind: str) -> None:
    s, p, t = _sample()
    b = s["meshes"][1]
    if kind == "tip":
        b["sections"][0][3:] = [0, 0]
    elif kind == "angle":
        b["sections"] = list(reversed(s["meshes"][2]["sections"]))
    elif kind == "gap":
        s["objects"][1]["position"] = [0, 0, 0.3]
    elif kind == "steps":
        b.update(steps=1, sections=b["sections"][::2])
    elif kind == "motion":
        s["motions"] = [dict(type="rigid", objects=["b"], period=2, angle=30)]
    elif kind == "fold":
        b["sections"][1][:3] = [0.3, -0.3, 0]
    elif kind == "wrong_mesh":
        s["meshes"][1] = dict(id="b", type="sphere")
    elif kind == "too_thick":
        for q in b["sections"]:
            q[3:] = [1.0, 1.0]
    original = deepcopy(s)
    result, proof = _run(s, p, t)
    assert not proof["adopted"] and proof["reason"]
    assert result is s and s == original
    assert missing_branch_surfaces(result, p, t)


def test_cache_revalidates_ownership_and_world_geometry_and_exports_rest() -> None:
    spec, p, t = _sample()
    s, _ = _run(spec, p, t)
    s["motions"] = [dict(type="rigid", objects=["a", "b", "c"], period=2, angle=30)]
    with geometry_cache():
        rest = prepare_rest(s)[1]
        moved = prepare({**s, "time": 0.5})[1]
        assert not np.array_equal(rest.triangles, moved.triangles)
        _check_shell(moved, 3)
        rest.triangles[:] = 0
        rest = prepare_rest(s)[1]
        _check_shell(rest, 3)
        changed = deepcopy(s)
        changed["objects"][1]["position"][0] = 0.4
        with pytest.raises(ValueError, match="根点"):
            prepare_rest(changed)
        with pytest.raises(ValueError, match="重复"):
            prepare_rest({**s, "forks": s["forks"] * 2})
        changed = deepcopy(s)
        changed["motions"][0]["objects"].remove("b")
        with pytest.raises(ValueError, match="运动"):
            prepare_rest(changed)
    package = compile_scene(s, (300, 180))
    vertices = np.frombuffer(b64decode(str(package["vertices"])), dtype="<f4").reshape(-1, 9)
    faces = np.frombuffer(b64decode(str(package["indices"])), dtype="<u4").reshape(-1, 3)
    assert np.array_equal(vertices[faces][:, :, :3], rest.triangles)
    assert np.array_equal(vertices[faces][:, :, 3:6], rest.normals)
    assert np.array_equal(vertices[faces][:, 0, 8], rest.owner)
