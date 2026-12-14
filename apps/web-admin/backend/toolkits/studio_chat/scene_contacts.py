"""静态装配的几何间隙与点对点贴合。仅测实际三角面，不推断部件的用途。"""

from copy import deepcopy
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import prepare_rest

type _Array = NDArray[np.float64]
_BLOCK = 16


def _dot(a: _Array, b: _Array) -> _Array:
    return np.einsum("...i,...i->...", a, b)


def _ratio(a: _Array, b: _Array) -> _Array:
    return np.divide(a, b, out=np.zeros_like(a), where=b != 0)


def _best(delta: _Array) -> _Array:
    rows = delta.reshape(-1, 3)
    return rows[int(np.argmin(_dot(rows, rows)))]


def _project(a: _Array, b: _Array) -> _Array:
    """双向检查顶点投影与边穿面；后者允许两个长薄件没有任何顶点落入对方。"""
    origin = b[:, :1]
    u, v = b[:, 1:2] - origin, b[:, 2:] - origin
    normal = np.cross(u, v)
    norm = _dot(normal, normal)
    p = a - origin
    t = _ratio(_dot(p, normal), norm)
    q = np.roll(p, -1, axis=1)
    s = np.roll(t, -1, axis=1)
    cross = p + (q - p) * _ratio(t, t - s)[..., None]
    # 重心坐标对沿法线的平移不敏感，可直接取各顶点和交点。
    both = np.concatenate((p, cross), axis=1)
    x = _dot(np.cross(both, v), normal)
    y = _dot(np.cross(u, both), normal)
    inside = (x >= 0) & (y >= 0) & (x + y <= norm) & (norm > 0)
    if np.any(inside[:, 3:] & (t * s <= 0) & (t != s)):
        return np.zeros(3)
    valid = inside[:, :3]
    if not np.any(valid):
        return np.full(3, np.inf)
    i, j = np.unravel_index(np.argmin(np.where(valid, t * t * norm, np.inf)), t.shape)
    return -normal[i, 0] * t[i, j]


def _distance_vector(a: _Array, b: _Array) -> _Array:
    """逐对计算三角面间的最短向量，方向从 a 指向 b。"""
    one = _project(a, b)
    if not np.any(one):
        return one
    two = -_project(b, a)
    if not np.any(two):
        return two
    # 线段间最短距离还可能在两条边内部；夹取参数后，重新投影触及端点的边。
    u = (np.roll(a, -1, axis=1) - a)[:, :, None]
    v = (np.roll(b, -1, axis=1) - b)[:, None]
    d = b[:, None] - a[:, :, None]
    uu, vv, uv = _dot(u, u), _dot(v, v), _dot(u, v)
    du, dv = _dot(d, u), _dot(d, v)
    den = np.maximum(uu * vv - uv * uv, 0)
    s = np.clip(_ratio(du * vv - dv * uv, den), 0, 1)
    t = np.clip(_ratio(s * uv - dv, vv), 0, 1)
    s = np.clip(_ratio(du + t * uv, uu), 0, 1)
    edges = _best(d + v * t[..., None] - u * s[..., None])
    return _best(np.stack((one, two, edges)))


def _bound(low: _Array, high: _Array, other_low: _Array, other_high: _Array) -> _Array:
    # 按轴累计以限制大网格成对筛选时的内存峰值。
    distance = np.zeros(np.broadcast_shapes(low.shape[:-1], other_low.shape[:-1]))
    for axis in range(3):
        gap = low[..., axis] - other_high[..., axis]
        np.maximum(gap, other_low[..., axis] - high[..., axis], out=gap)
        np.maximum(gap, 0, out=gap)
        distance += gap * gap
    return distance


@dataclass
class _Shell:
    faces: _Array
    low: _Array
    high: _Array
    size: float
    group_low: _Array
    group_high: _Array
    stride: int


def _shell(faces: _Array) -> _Shell:
    low = faces.min(axis=(0, 1))
    high = faces.max(axis=(0, 1))
    stride = min(len(faces), _BLOCK)
    # 以三角面质心的空间码聚类，避免两个细分曲面的全量笛卡尔积。
    if len(faces) > stride:
        quant = np.clip(
            (faces.mean(axis=1) - low) / np.maximum(high - low, 1e-12) * 1023, 0, 1023
        ).astype(np.int64)
        code = np.zeros(len(faces), np.int64)
        for bit in range(10):
            code |= (((quant >> bit) & 1) @ np.array([1, 2, 4])) << (3 * bit)
        faces = faces[np.argsort(code, kind="stable")]
        if len(faces) % stride:
            faces = np.concatenate((faces, faces[: (-len(faces)) % stride]))
    grouped = faces.reshape(-1, stride * 3, 3)
    return _Shell(
        faces,
        low,
        high,
        float(np.linalg.norm(high - low)),
        grouped.min(axis=1),
        grouped.max(axis=1),
        stride,
    )


def _shortlist(values: _Array, count: int) -> tuple[NDArray[np.intp], NDArray[np.intp]]:
    flat = values.ravel()
    keys = np.argpartition(flat, count - 1)[:count] if count < len(flat) else np.arange(len(flat))
    row, col = np.unravel_index(keys, values.shape)
    return row, col


def _closest(a: _Shell, b: _Shell, limit: int) -> _Array:
    # 包围盒只用于裁剪。达到上限时仅报告真实候选表面间距的上界，不把盒子重叠当成贴合。
    coarse = _bound(a.group_low[:, None], a.group_high[:, None], b.group_low, b.group_high)
    i, j = _shortlist(coarse, 128)
    ai = i[:, None] * a.stride + np.arange(a.stride)
    bi = j[:, None] * b.stride + np.arange(b.stride)
    left, right = a.faces[ai], b.faces[bi]
    fine = _bound(
        left.min(axis=2)[:, :, None],
        left.max(axis=2)[:, :, None],
        right.min(axis=2)[:, None],
        right.max(axis=2)[:, None],
    )
    row, cell = _shortlist(fine.reshape(len(i), -1), limit)
    return _distance_vector(left[row, cell // b.stride], right[row, cell % b.stride])


def _parts(spec: Record, ids: set[str]) -> dict[str, _Shell]:
    scene, geometry = prepare_rest(spec)
    parts = {
        item.id: _shell(geometry.triangles[geometry.owner == i].astype(np.float64))
        for i, item in enumerate(scene.objects)
        if item.id in ids
    }
    if parts.keys() != ids:
        raise ValueError("连接分析只接受已存在的实例 ID")
    return parts


def contact_report(spec: Record, ids: set[str]) -> Record:
    """返回静止姿态下组内最近候选的世界间隙上界。单件没有邻居，以空串表示。"""
    parts = _parts(spec, ids)
    if not parts:
        return {"parts": []}
    names = list(parts)
    low = np.stack([p.low for p in parts.values()])
    high = np.stack([p.high for p in parts.values()])
    bounds = np.sqrt(_bound(low[:, None], high[:, None], low, high))
    distance = np.full_like(bounds, np.inf)
    np.fill_diagonal(bounds, np.inf)
    rows = []
    for i, name in enumerate(names):
        inspected = 0
        for j in np.argsort(bounds[i], kind="stable"):
            if bounds[i, j] >= distance[i].min() or inspected >= 10:
                break
            if np.isinf(distance[i, j]):
                delta = _closest(parts[name], parts[names[j]], 256)
                distance[i, j] = distance[j, i] = np.linalg.norm(delta)
            inspected += 1
    for i, name in enumerate(names):
        nearest = int(np.argmin(distance[i]))
        rows.append(
            {
                "id": name,
                "nearest": names[nearest] if len(names) > 1 else "",
                "gap": round(float(distance[i, nearest]), 7) if len(names) > 1 else 0.0,
                "size": round(parts[name].size, 7),
            }
        )
    return {"parts": rows}


def _validate_pairs(pairs: list[tuple[str, str]], minimum: int, maximum: int) -> None:
    if (
        not isinstance(pairs, list)
        or not minimum <= len(pairs) <= maximum
        or any(
            not isinstance(pair, (tuple, list))
            or len(pair) != 2
            or not all(isinstance(key, str) for key in pair)
            for pair in pairs
        )
    ):
        raise ValueError(f"请指定 {minimum} 至 {maximum} 组有向连接")


def joint_gaps(spec: Record, pairs: list[tuple[str, str]]) -> list[float]:
    """按给定顺序测量最多 32 对真实表面的距离上界，反向重复测量共用结果。"""
    _validate_pairs(pairs, 0, 32)
    if not pairs:
        return []
    parts = _parts(spec, {key for pair in pairs for key in pair})
    cache: dict[tuple[str, str], float] = {}
    gaps = []
    for a, b in pairs:
        key = (a, b) if a < b else (b, a)
        if key not in cache:
            cache[key] = (
                float(np.linalg.norm(_closest(parts[key[0]], parts[key[1]], 4096)))
                if a != b
                else 0.0
            )
        gaps.append(cache[key])
    return gaps


def snap_parts(spec: Record, pairs: list[tuple[str, str]]) -> Record:
    """按 (子件, 母件) 移动显式独立实例。只允许局部贴合，所有操作在副本中完成。"""
    _validate_pairs(pairs, 1, 12)
    pending = dict(pairs)
    if len(pending) != len(pairs):
        raise ValueError("同一子件只可指定一次")
    ids = set(pending) | set(pending.values())
    parts = _parts(spec, ids)
    result = deepcopy(spec)
    objects = {item["id"]: item for item in result.get("objects", [])}
    # 环形重复已编译成独立实例；只在同名基件、后缀和网格引用都吻合时按组保护。
    radial: set[str] = set()
    for key, instance in objects.items():
        base, marker, suffix = key.rpartition(".radial.")
        if (
            marker
            and suffix.isdecimal()
            and base in objects
            and objects[base]["mesh"] == instance["mesh"]
        ):
            radial.update((base, key))
    if not ids <= objects.keys() or ids & radial:
        raise ValueError("不可移动或依赖阵列成员")
    while pending:
        target = next((key for key, parent in pending.items() if parent not in pending), None)
        if target is None:
            raise ValueError("连接不允许自身或循环依赖")
        anchor = pending.pop(target)
        a, b = parts[target], parts[anchor]
        delta = _closest(a, b, 4096)
        gap = float(np.linalg.norm(delta))
        span = min(a.size, b.size)
        if gap <= max(1e-8, 1e-6 * span):
            continue
        if gap > min(0.65 * a.size, 0.18 * max(a.size, b.size) + 0.12 * span):
            raise ValueError(f"{target} 与 {anchor} 距离过大，先修正粗定位")
        thickness = min(float(np.min(a.high - a.low)), float(np.min(b.high - b.low)))
        inset = min(0.002 * span, 0.035 * thickness)
        item = objects[target]
        start = np.asarray(item["position"], np.float32)
        # 用底层实际的单精度平移量复验。过薄的部件无法稳定内嵌时仅接触。
        for overlap in (inset, 0.0):
            end = (start + delta * (1 + overlap / gap)).astype(np.float32)
            moved = _shell(a.faces + (end - start))
            if np.linalg.norm(_closest(moved, b, 4096)) <= max(1e-6, span * 1e-5):
                item["position"] = end.tolist()
                parts[target] = moved
                break
        else:
            raise ValueError(f"{target} 未能稳定贴合 {anchor}")
    # 最终以场景编译器重建顶点，防止大坐标下的浮点消减损失造成虚假贴合。
    for (child, parent), gap in zip(pairs, joint_gaps(result, pairs), strict=True):
        if gap > max(1e-6, 1e-5 * min(parts[child].size, parts[parent].size)):
            raise ValueError(f"{child} 与 {parent} 复验仍存在间隙")
    return result
