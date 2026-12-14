"""显式共根放样的局部融合。按世界空间端环切除平盖，用共用顶点与法线重建分叉鞍部。"""

from hashlib import sha256
from typing import TYPE_CHECKING

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from toolkits.studio_chat.scene_fork_hull import partition
from toolkits.studio_chat.scene_fork_intersection import check_pairs
from toolkits.studio_chat.scene_mesh_cache import current_cache
from toolkits.studio_chat.scene_motion import Wave, bound_motions
from toolkits.studio_chat.scene_weld import _End, _Key, _sample, _Strip, _strip, _unit, _zip

if TYPE_CHECKING:
    from toolkits.studio_chat.scene_geometry import Scene


class Port(BaseModel):
    """相接的非退化端环，以实例名和控制点先后顺序定位。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    id: _Key
    end: _End


class Fork(BaseModel):
    """首端为根，其余为独立分枝。仅对明确授权的实心连续体生成共同表面。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    ports: list[Port] = Field(min_length=3, max_length=4, fail_fast=True)


class _FoldedSaddle(ValueError):
    """内鞍面发生角度冲突，可以保留外环换一种内切口几何再验。"""


def _closed(patches: list[np.ndarray], center: np.ndarray) -> None:
    # 核实还原到实际 float32 输出后的连边，不能用未量化的索引空间结果代替。
    vertices, inverse = np.unique(np.vstack(patches).reshape(-1, 3), axis=0, return_inverse=True)
    ids = inverse.reshape(-1, 3).astype(np.int64)
    n = len(vertices)
    following = np.roll(ids, -1, axis=1)
    edges = np.sort((n * ids + following).ravel())
    reverse = np.sort((n * following + ids).ravel())
    if (
        np.any(ids == following)
        or np.any(edges[1:] == edges[:-1])
        or not np.array_equal(edges, reverse)
        or 2 * n - len(ids) != 4
    ):
        raise ValueError("融合后未得到单层封闭、反向配对的零亏格网格")
    # 边配对不能排除曲面穿过自身。寻找能看见全部面的内部点，要求每个面
    # 对它严格正向，且向单位球的覆盖次数恰为一。急弯找不到中心时改查局部面片相交。
    a, b, c = vertices[ids].astype(float).transpose(1, 0, 2)
    normals = _unit(np.cross(b - a, c - a))
    levels = ((a - center) * normals).sum(axis=1)
    eps = float(np.max(np.abs(levels))) * 1e-7
    delta = np.zeros(3)
    for _ in range(24):
        # 对当前最深的违约半空间作有界次数投影，不挪动任何设计顶点。
        margin = levels - normals @ delta
        i = int(margin.argmin())
        if margin[i] > eps:
            break
        delta += (margin[i] - 2 * eps) * normals[i]
    else:
        check_pairs(vertices, ids, normals)
        return
    x, y, z = (_unit(t - (center + delta)) for t in (a, b, c))
    height = (x * np.cross(y, z)).sum(axis=1)
    base = 1 + (x * y + y * z + z * x).sum(axis=1)
    winding = np.arctan2(height, base).sum() / (2 * np.pi)
    if np.any(height <= 0) or not np.isclose(winding, 1, rtol=0, atol=1e-6):
        raise ValueError("分叉整体存在退化或多重覆盖")


def _hub(
    strips: list[_Strip], *, spherical_core: bool = False
) -> tuple[list[np.ndarray], np.ndarray, np.ndarray, np.ndarray]:
    centers = np.stack([s.rings[0].mean(axis=0) for s in strips])
    origin = centers.mean(axis=0)
    # 一次谐波还原椭圆的两条生成向量。用奇异值检测真实厚度，非均匀实例缩放也适用。
    basis = np.stack([_sample(s.rings[:1], 4)[0, :2] for s in strips]) - centers[:, None]
    radii = np.linalg.svd(basis, compute_uv=False)
    if radii.min() < 1e-7 or np.linalg.norm(centers - origin, axis=1).max() > 0.1 * radii.min():
        raise ValueError("共根端口退化或不在同一个根点")
    axes = _unit(np.cross(basis[:, 0], basis[:, 1]))
    # 为每个端口保留不相交的角域。短枝或小夹角时若无法在邻域内退出交叠区，则拒绝融合。
    pairs = axes @ axes.T - 2 * np.eye(len(strips))
    separation = np.arccos(pairs.max(axis=1).clip(-1, 1))
    angle = np.minimum(1.0, 0.43 * separation)
    if angle.min() < 0.15:
        i = int(angle.argmin())
        j = int(pairs[i].argmax())
        raise ValueError(
            f"分叉端口方向过于接近，第{i + 1}、{j + 1}口实测 {np.degrees(separation[i]):.2f}°，须至少 {np.degrees(0.15 / 0.43):.2f}°。共根只共享第一点，各口第二点减去第一点的向量必须向各自枝梢分开，不能平行。"
        )
    distance = radii[:, 0] / np.tan(angle)
    if spherical_core:
        # 极扁端环的实际射线会令鞍部法向翻转。重建时仅将内侧切口约束到同一球面，
        # 原来的外侧环、半轴与法线仍由真实放样提供，不改变安全检查或网格限额。
        limits = np.asarray(
            [np.min((s.rings[-1] - origin) @ axis) for s, axis in zip(strips, axes, strict=True)]
        )
        sphere_radius = min(0.68 * float(limits.min()), float(np.median(radii[:, 0])))
        if sphere_radius <= 1e-7:
            raise ValueError("共根邻域缺少正向球面重建空间")
        distance = sphere_radius * np.cos(angle)
    rings, spherical = [], []
    for i, s in enumerate(strips):
        bound = s.rings[-1] - origin
        actual = float(np.min(bound @ axes[i]))
        required = distance[i] * 1.02
        if actual <= required:
            raise ValueError(
                f"分叉退出交叠区所需长度超过邻域，第{i + 1}口半径 {radii[i, 0]:.4g}，最近夹角 {np.degrees(separation[i]):.2f}°，实际轴向净长 {actual:.4g}，须大于 {required:.4g} 个世界单位。保持各口首段方向不同，拉开夹角或延长首段。"
            )
        count = min(18, s.rings.shape[1])
        radial = _sample(s.rings[:1], count)[0] - centers[i]
        if spherical_core:
            radial = _unit(radial) * (sphere_radius * np.sin(angle[i]))
        rings.append(radial + distance[i] * axes[i])
        # 球图上的同一端口严格共面，剖分完成后使用原椭圆的位置，不拉圆实际截面。
        spherical.append(np.cos(angle[i]) * axes[i] + np.sin(angle[i]) * _unit(radial))

    labels = np.repeat(np.arange(len(strips)), [len(r) for r in rings])
    new, faces, owners = partition(np.vstack(spherical), labels)
    rays = _unit(np.vstack(rings))
    inserted = _unit(np.stack([rays[group].sum(axis=0) for group in new]))
    # 沿每条球面射线计算各外伸半椭圆柱的交距，反向半空间以半椭球封底。
    # 只组合本条共享边（或三方交点）的参与枝。归一化负幂平均偏向细枝，
    # 等半径时原样保持，避免端口越多鞍部越鼓。固定端环和外圈均不参与平滑。
    frame = np.concatenate((basis, (radii[:, :1] * axes)[:, None]), axis=1)
    local = inserted @ np.linalg.inv(frame)
    local[:, :, 2] = np.minimum(local[:, :, 2], 0)
    reach = 1.0 / np.maximum(np.linalg.norm(local, axis=2), 1e-12)
    extent = np.array(
        [np.mean(reach[labels[group], j] ** -4) ** -0.25 for j, group in enumerate(new)]
    )
    if spherical_core:
        extent.fill(sphere_radius)
    patch = np.vstack([*rings, inserted * extent[:, None]])
    x, y, z = patch[faces].transpose(1, 0, 2)
    if np.any((_unit(np.cross(y - x, z - x)) * _unit(x)).sum(axis=1) <= 1e-6):
        raise _FoldedSaddle("分叉鞍部球图出现反折或端口互相遮挡")
    return rings, patch + origin, faces, owners


def _replace(
    strips: list[_Strip],
    faces: list[np.ndarray],
    normals: list[np.ndarray],
    *,
    spherical_core: bool = False,
) -> list[tuple[np.ndarray, np.ndarray]]:
    rings, patch, core, owners = _hub(strips, spherical_core=spherical_core)
    vertices = np.vstack([patch, *(s.rings[-1] for s in strips)]).astype(np.float32)
    inner, outer = 0, len(patch)
    indices = [core]
    labels = [owners]
    for i, (ring, strip) in enumerate(zip(rings, strips, strict=True)):
        m, n = len(ring), strip.rings.shape[1]
        pair = np.r_[inner : inner + m, outer : outer + n]
        indices.append(pair[_zip(m, n)])
        labels.append(np.full(m + n, i))
        inner += m
        outer += n
    # 全部所有者共用同一组法线，按角度加权减小不等分段和细长三角的明暗偏差。
    ids = np.vstack(indices)
    owner = np.concatenate(labels)
    triangles = vertices[ids]
    edge = _unit(np.roll(triangles, -1, axis=1) - triangles)
    previous = -np.roll(edge, 1, axis=1)
    cross = _unit(np.cross(edge[:, 0], previous[:, 0]))
    angle = np.arccos((edge * previous).sum(axis=2).clip(-1, 1))
    shade = np.zeros_like(vertices)
    np.add.at(shade, ids, angle[:, :, None] * cross[:, None, :])
    shade[: len(patch)] = _unit(shade[: len(patch)])
    shade[len(patch) :] = np.vstack([s.normals[-1] for s in strips])
    if np.any((cross * shade[ids].mean(axis=1)).sum(axis=1) <= 0):
        raise _FoldedSaddle("分叉局部出现反折或法线冲突")
    result = []
    for i, strip in enumerate(strips):
        keep = np.ones(len(faces[i]), dtype=bool)
        for span in strip.cuts:
            keep[span] = False
        points = np.vstack((faces[i][keep], triangles[owner == i]))
        result.append((points, np.vstack((normals[i][keep], shade[ids[owner == i]]))))
    if sum(len(p) for p, _ in result) > sum(map(len, faces)):
        raise ValueError("分叉融合超过原有总面数预算")
    _closed([p for p, _ in result], np.mean([s.rings[0].mean(axis=0) for s in strips], axis=0))
    return result


def fuse_instances(
    scene: "Scene", faces: list[np.ndarray], normals: list[np.ndarray], keys: list[bytes]
) -> None:
    """只改实例副本。拒绝重复端口、非放样、二次接缝和运动不一致的集合。"""
    from toolkits.studio_chat.scene_geometry import _Loft

    lookup = {obj.id: i for i, obj in enumerate(scene.objects)}
    meshes = {m.id: m for m in scene.meshes}
    binding: dict[str, int | tuple[float, ...]] = {}
    for index, motion in enumerate(bound_motions(scene)):
        binding.update({obj: index for obj in motion.objects})
        if isinstance(motion, Wave):
            binding.update({f.id: (index, *f.anchor) for f in motion.followers})
    occupied = {key for edge in scene.seams for key in (edge.left, edge.right)}
    cache = current_cache()
    for fork in scene.forks:
        group: list[int] = []
        selected: list[_Loft] = []
        for port in fork.ports:
            if port.id not in lookup or port.id in occupied:
                raise ValueError("分叉引用缺失、重复或另有接缝的实例")
            if binding.get(port.id) != binding.get(fork.ports[0].id):
                raise ValueError("共根连续体必须绑定相同运动")
            occupied.add(port.id)
            i = lookup[port.id]
            mesh = meshes[scene.objects[i].mesh]
            if not isinstance(mesh, _Loft):
                raise ValueError("分叉端口必须为实心放样")
            group.append(i)
            selected.append(mesh)
        signature = b""
        if cache is not None:
            signature = (
                b"fork"
                + sha256(
                    fork.model_dump_json().encode() + b"".join(keys[i] for i in group)
                ).digest()
            )
            hits = [cache.get(signature + j.to_bytes(1)) for j in range(len(group))]
            if all(h is not None for h in hits):
                for i, hit in zip(group, hits, strict=True):
                    assert hit is not None
                    faces[i], normals[i] = hit
                continue
        strips = [
            _strip(mesh, faces[i], normals[i], port.end, False, fork=True)
            for mesh, i, port in zip(selected, group, fork.ports, strict=True)
        ]
        patches = [faces[i] for i in group]
        shading = [normals[i] for i in group]
        try:
            pieces = _replace(strips, patches, shading)
        except _FoldedSaddle:
            # 仅为异常扁平的口补做一次局部重建。平行、错误拓扑和相交检查失败均原样退回。
            aspect = []
            for strip in strips:
                section = strip.rings[0]
                radii = np.linalg.svd(section - section.mean(axis=0), compute_uv=False)
                aspect.append(radii[0] / max(radii[1], 1e-10))
            if max(aspect) < 1.75:
                raise
            pieces = _replace(strips, patches, shading, spherical_core=True)
        for j, i in enumerate(group):
            faces[i], normals[i] = pieces[j]
            if cache is not None:
                cache.store(signature + j.to_bytes(1), pieces[j])
