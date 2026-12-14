"""放样的局部接缝。由两件实际世界空间网格重建窄环带，共享边界坐标与法线。"""

from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING, Annotated, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from toolkits.studio_chat.scene_mesh_cache import current_cache
from toolkits.studio_chat.scene_motion import Wave, bound_motions

if TYPE_CHECKING:
    from toolkits.studio_chat.scene_geometry import Scene, _Loft

type _Key = Annotated[str, Field(pattern=r"^[\w.-]{1,64}$")]
type _End = Literal["start", "end"]


class Seam(BaseModel):
    """一对放样的相接端。左右表示有向拼接的先后，不强制物体在画面中的位置。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    left: _Key
    leftEnd: _End
    right: _Key
    rightEnd: _End


@dataclass(frozen=True)
class _Strip:
    # 从接点向物件内部排列，环周顶点次序统一到左侧出发、朝右前进的方向。
    rings: np.ndarray
    normals: np.ndarray
    cuts: list[slice]


def _strip(
    mesh: "_Loft",
    faces: np.ndarray,
    normals: np.ndarray,
    end: _End,
    left: bool,
    *,
    fork: bool = False,
) -> _Strip:
    start = end == "start"
    tips = (mesh.roundStart or mesh.sections[0][3] == 0, mesh.roundEnd or mesh.sections[-1][3] == 0)
    if tips[0 if start else 1] or (not mesh.caps and not tips[1 if start else 0]):
        raise ValueError("接缝端不能收尖或圆钝，外端必须闭合")
    # 与 scene_sweep.sweep 中先低半带、后高半带、最后平盖的次序一致。
    n = mesh.segments
    caps = 2 - sum(tips) if mesh.caps else 0
    side = len(faces) // n - caps
    bands = (side + sum(tips)) // 2
    if (2 * bands + caps - sum(tips)) * n != len(faces) or bands < (3 if fork else 5):
        raise ValueError("接缝邻域没有足够的独立环带")
    base = bands - int(tips[0])
    # 分叉独占实例，只在中心重建。外端至少保留一圈完整原始环带及可能存在的收尖。
    depth = min(bands - 1 - sum(tips), 12) if fork else min((bands - 1) // 2, 8)
    if depth < 2:
        raise ValueError("分叉邻域没有足够的独立环带")
    indices = np.arange(depth + 1)
    sample = (indices if start else base - 1 - indices)[:, None] * n + np.arange(n)
    if start == left:
        sample = sample[:, (-np.arange(n)) % n]
    rings = faces[sample, 0 if start else 2].astype(float)
    shade = normals[sample, 0 if start else 2].astype(float)
    centers = rings.mean(axis=1)
    distance = np.linalg.norm(centers - centers[0], axis=1)
    # 控制过渡宽度，保留两侧较远的全部环、极点和原始法线。
    radius = np.linalg.norm(rings[0] - centers[0], axis=1).mean()
    reach = radius * (2 if fork else 0.55)
    k = min(depth, max(3 if fork else 2, int(np.searchsorted(distance, reach))))
    if min(np.diff(distance[: k + 1])) <= 1e-8:
        raise ValueError("接缝邻环回折")
    lower = 0 if start else base - k
    upper = base if start else side - k
    cap = side if start else len(faces) // n - 1
    cuts = [
        slice(i * n, (i + count) * n)
        for i, count in ((lower, k), (upper, k), (cap, int(mesh.caps)))
    ]
    return _Strip(rings[: k + 1], shade[: k + 1], cuts)


def _unit(a: np.ndarray) -> np.ndarray:
    length = np.linalg.norm(a, axis=-1, keepdims=True)
    if not np.all(np.isfinite(length)) or np.any(length < 1e-10):
        raise ValueError("接缝切线或法线退化")
    return a / length


def _sample(rings: np.ndarray, count: int) -> np.ndarray:
    # 原环是经刚体和非均匀缩放变换的椭圆。一次谐波可精确复原两条半轴，避免线性重采样缩径。
    n = rings.shape[1]
    if n == count:
        return rings

    def basis(m: int) -> np.ndarray:
        t = np.arange(m) * (2 * np.pi / m)
        return np.column_stack((np.cos(t), np.sin(t)))

    center = rings.mean(axis=1, keepdims=True)
    return center + basis(count) @ ((2 / n * basis(n).T) @ (rings - center))


def _align(a: _Strip, b: _Strip) -> _Strip:
    # 保持原缠绕方向，仅改变第二个环的起始下标。就近选相位，防止不同局部轴产生斜跨连线。
    n = b.rings.shape[1]
    ref = _sample(a.rings[:1], n)[0]
    index = (np.arange(n)[:, None] + np.arange(n)) % n
    shift = np.argmin(np.sum((ref - b.rings[0, index]) ** 2, axis=(1, 2)))
    order = index[shift]
    return _Strip(b.rings[:, order], b.normals[:, order], b.cuts)


def _zip(n: int, m: int) -> np.ndarray:
    # 两条有向环以边中点所在圆周参数的先后推进。各边仅消耗一次，无 T 结点。
    i = j = 0
    faces = []
    while i < n or j < m:
        if (2 * i + 1) * m <= (2 * j + 1) * n:
            faces.append((i % n, (i + 1) % n, n + j % m))
            i += 1
        else:
            faces.append((i % n, n + (j + 1) % m, n + j % m))
            j += 1
    return np.asarray(faces)


def _bridge(
    strip: _Strip, shared: np.ndarray, normal: np.ndarray, along: np.ndarray, sign: int
) -> tuple[np.ndarray, np.ndarray]:
    count = len(shared)
    k = len(strip.rings) - 1
    rings = _sample(strip.rings, count)
    path = np.linalg.norm(np.diff(rings.mean(axis=1), axis=0), axis=1)
    arc = np.r_[0.0, np.cumsum(path)]
    u = (arc / arc[-1])[:, None, None]
    d0 = along * sign * arc[-1]
    d1 = (rings[-1] - rings[-2]) * arc[-1] / path[-1]
    # 保留两侧接入的斜率。最内层两段共用逐点切向，接缝前后对应母线斜率完全一致。
    grid = shared + u * (
        d0 + u * (3 * (rings[-1] - shared) - 2 * d0 - d1 + u * (2 * (shared - rings[-1]) + d0 + d1))
    )
    grid[1] = shared + sign * path[0] * along
    grid[-1] = rings[-1]
    angular = np.roll(grid, -1, axis=1) - np.roll(grid, 1, axis=1)
    shade = _unit(np.cross(angular, sign * np.gradient(grid, arc, axis=0)))
    shade[0] = normal
    # 只在本次重建与原有环带的交界改变分段数。共享环及相邻一整圈使用相同分段。
    vertices = np.vstack((grid[:-1].reshape(-1, 3), strip.rings[-1]))
    directions = np.vstack((shade[:-1].reshape(-1, 3), strip.normals[-1]))
    regular = _zip(count, count)
    edge = _zip(count, len(strip.rings[-1]))
    indices = np.vstack([*(regular + i * count for i in range(k - 1)), edge + (k - 1) * count])
    if sign < 0:
        indices = indices[:, ::-1]
    faces = vertices[indices].astype(np.float32)
    normals = directions[indices].astype(np.float32)
    cross = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
    if np.any(np.sum(cross * normals.mean(axis=1), axis=1) <= 0):
        raise ValueError("接缝局部出现反折或退化三角形")
    return faces, normals


def _weld(a: _Strip, b: _Strip) -> list[tuple[np.ndarray, np.ndarray]]:
    b = _align(a, b)
    count = min(a.rings.shape[1], b.rings.shape[1])
    left, right = _sample(a.rings, count), _sample(b.rings, count)
    p, q = left.mean(axis=1), right.mean(axis=1)
    incoming, outgoing = _unit(p[0] - p[-1]), _unit(q[-1] - q[0])
    if incoming @ outgoing < 0.75:
        raise ValueError("两端方向不是顺接关系")
    radius = np.minimum(
        np.linalg.norm(left[0] - p[0], axis=1), np.linalg.norm(right[0] - q[0], axis=1)
    )
    if np.linalg.norm(p[0] - q[0]) > 0.1 * min(radius) or np.any(
        np.linalg.norm(left[0] - right[0], axis=1) > 0.6 * radius
    ):
        raise ValueError("两端截面或轴心差异过大")
    shared = (left[0] + right[0]) / 2
    axis = _unit(incoming + outgoing)
    shared -= np.outer((shared - shared.mean(axis=0)) @ axis, axis)
    span = np.linalg.norm(q[-1] - p[-1])
    if span < 1e-8 or (q[-1] - p[-1]) @ axis <= 0:
        raise ValueError("接缝所在的母线无法沿轴延伸")
    along = (right[-1] - left[-1]) / span
    normal = _unit(np.cross(np.roll(shared, -1, axis=0) - np.roll(shared, 1, axis=0), along))
    return [_bridge(a, shared, normal, along, -1), _bridge(b, shared, normal, along, 1)]


def weld_instances(
    scene: "Scene", faces: list[np.ndarray], normals: list[np.ndarray], keys: list[bytes]
) -> None:
    """只替换实例几何列表中的对应项，模板与缓存数组只读。按原 owner 拆回，确保遮挡和材质归属不变。"""
    from toolkits.studio_chat.scene_geometry import _Loft

    lookup = {obj.id: i for i, obj in enumerate(scene.objects)}
    meshes = {m.id: m for m in scene.meshes}
    binding: dict[str, int | tuple[float, ...]] = {}
    for index, motion in enumerate(bound_motions(scene)):
        binding.update({obj: index for obj in motion.objects})
        if isinstance(motion, Wave):
            binding.update({f.id: (index, *f.anchor) for f in motion.followers})
    occupied: set[tuple[str, str]] = set()
    selected: dict[int, _Loft] = {}
    for seam in scene.seams:
        if seam.left == seam.right or binding.get(seam.left) != binding.get(seam.right):
            raise ValueError("接缝必须连接同一动作下的两个独立实例")
        for name, end in ((seam.left, seam.leftEnd), (seam.right, seam.rightEnd)):
            if name not in lookup or (name, end) in occupied:
                raise ValueError("接缝引用了缺失实例或重复端面")
            occupied.add((name, end))
            i = lookup[name]
            mesh = meshes[scene.objects[i].mesh]
            if not isinstance(mesh, _Loft):
                raise ValueError("接缝两侧必须是连续放样")
            selected[i] = mesh
    cache = current_cache()
    signature = b""
    if cache is not None:
        # 几何键和接缝声明共同参与缓存。实例名相同而位置或分段变化时仍重新制网。
        summary = sha256()
        for seam in scene.seams:
            summary.update(seam.model_dump_json().encode())
        for i in selected:
            summary.update(i.to_bytes(2))
            summary.update(keys[i])
        signature = b"seams" + summary.digest()
        hits = [cache.get(signature + i.to_bytes(2)) for i in selected]
        if all(hit is not None for hit in hits):
            for i, hit in zip(selected, hits, strict=True):
                assert hit is not None
                faces[i], normals[i] = hit
            return
    kept = {i: np.ones(len(faces[i]), bool) for i in selected}
    extra: dict[int, list[tuple[np.ndarray, np.ndarray]]] = {i: [] for i in selected}
    for seam in scene.seams:
        i, j = lookup[seam.left], lookup[seam.right]
        a = _strip(selected[i], faces[i], normals[i], seam.leftEnd, True)
        b = _strip(selected[j], faces[j], normals[j], seam.rightEnd, False)
        for idx, strip, patch in zip((i, j), (a, b), _weld(a, b), strict=True):
            for span in strip.cuts:
                if not kept[idx][span].all():
                    raise ValueError("相邻接缝过渡区相交")
                kept[idx][span] = False
            extra[idx].append(patch)
    for i, mask in kept.items():
        vertices = np.vstack([faces[i][mask], *(patch[0] for patch in extra[i])])
        if len(vertices) > len(faces[i]):
            raise ValueError("接缝超过实例面数预算")
        faces[i] = vertices
        normals[i] = np.vstack([normals[i][mask], *(patch[1] for patch in extra[i])])
        if cache is not None:
            cache.store(signature + i.to_bytes(2), (faces[i], normals[i]))
