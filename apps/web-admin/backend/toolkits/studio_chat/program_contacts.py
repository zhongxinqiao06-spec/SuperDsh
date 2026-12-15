"""自由程序的世界空间装配检查。只证明分离，投影重合时保留未知。"""

import math
from collections import Counter, defaultdict
from typing import Any, TypeGuard

import numpy as np

_MAX_NODES = 4096
_MAX_GROUP = 192
_MAX_FINDINGS = 5
_SOLID = {"solid", "primary", "anchor"}


def _valid(values: object, size: int) -> TypeGuard[list[float] | tuple[float, ...]]:
    return (
        isinstance(values, (list, tuple))
        and len(values) == size
        and all(type(x) in (int, float) and -1e30 < x < 1e30 for x in values)
    )


def _bounds(row: dict[str, Any]) -> tuple[list[float], list[float]] | None:
    lo, hi = row.get("lo"), row.get("hi")
    if not _valid(lo, 3) or not _valid(hi, 3):
        return None
    if any(a > b for a, b in zip(lo, hi, strict=True)) or math.dist(lo, hi) < 1e-30:
        return None
    axes = row.get("axes")
    # 缺少额外方向时沿该方向不作判断，不能把缺测投影当作原点处的实体。
    if not _valid(axes, 12) or any(axes[i] > axes[i + 1] for i in range(0, 12, 2)):
        axes = [-1e32, 1e32] * 6
    return [*lo, *axes[::2]], [*hi, *axes[1::2]]


def _gaps(
    low: np.ndarray, high: np.ndarray, a: np.ndarray, b: np.ndarray, epsilon: np.ndarray
) -> np.ndarray:
    """正交轴可合成欧氏距离下界。斜向单位轴彼此不正交，只能与前者取最大值。"""
    delta = np.maximum(low[a] - high[b], low[b] - high[a])
    rect = np.linalg.norm(np.maximum(delta[:, :3], 0), axis=1)
    lower = np.maximum(rect, delta[:, 3:].max(axis=1))
    return np.maximum(0.0, lower - epsilon[a] - epsilon[b])


def _components(close: np.ndarray) -> list[list[int]]:
    remaining = set(range(len(close)))
    parts = []
    while remaining:
        seed = remaining.pop()
        cluster = [seed]
        for index in cluster:
            neighbors = remaining.intersection(np.flatnonzero(close[index]).tolist())
            remaining.difference_update(neighbors)
            cluster.extend(neighbors)
        parts.append(sorted(cluster))
    return sorted(parts, key=len, reverse=True)


def inspect_connections(nodes: list[dict[str, Any]]) -> dict[str, Any]:
    """检查指定连接及紧密组件内部的离群件。仅明确要求连接且证明分离的结果可阻断。

    checked 计实际比较次数，missing 计不可核实的目标。gap 是世界距离下界，
    ratio 按从件包围盒对角线归一；身份缺失、超限和推断结果均不能自动移动零件。
    """
    batch = nodes[:_MAX_NODES]
    counts = Counter(r["id"] for r in batch if type(r.get("id")) is int)
    rows, bounds = [], []
    for row in batch:
        key = row.get("id")
        if type(key) is not int or key < 0 or counts[key] != 1:
            continue
        pair = _bounds(row)
        if pair is not None:
            rows.append(row)
            bounds.append(pair)
    index = {r["id"]: i for i, r in enumerate(rows)}
    groups: dict[int, list[int]] = defaultdict(list)
    pairs: list[tuple[int, int]] = []
    findings: list[dict[str, Any]] = []
    missing = 0
    truncated = len(batch) < len(nodes)
    low, high = np.asarray(bounds, dtype=float).reshape(-1, 2, 9).transpose(1, 0, 2)
    sizes = np.linalg.norm(high[:, :3] - low[:, :3], axis=1)
    # 容忍世界坐标偏移引起的 Float32 顶点及变换舍入误差。
    scale = np.maximum(np.abs(low[:, :3]), np.abs(high[:, :3])).max(axis=1)
    epsilon = np.maximum(1e-12, scale * 16 * np.finfo(np.float32).eps)

    for i, r in enumerate(rows):
        target = r.get("attachTo")
        if target is not None:
            if type(target) is not int or target not in index or index[target] == i:
                missing += 1
            else:
                pairs.append((i, index[target]))
        group = r.get("group")
        if type(group) is int and group > 0 and r.get("role", "solid") in _SOLID:
            groups[group].append(i)

    def record(i: int, j: int, gap: float, explicit: bool) -> None:
        node, other = rows[i], rows[j]
        findings.append(
            {
                "id": node["id"],
                "other": other["id"],
                "name": str(node.get("name", ""))[:60],
                "otherName": str(other.get("name", ""))[:60],
                "group": node.get("group"),
                "groupName": str(node.get("groupName", ""))[:60],
                "line": node.get("line", 0),
                "gap": float(f"{gap:.6g}"),
                "ratio": float(f"{gap / sizes[i]:.5g}"),
                "explicit": explicit,
            }
        )

    checked = len(pairs)
    if pairs:
        a, b = np.asarray(pairs).T
        for (i, j), gap in zip(pairs, _gaps(low, high, a, b, epsilon), strict=True):
            if gap > 0:
                record(i, j, gap, True)
    explicit_count = len(findings)
    # 仅在同一紧密组件内推断。大组跳过而非截去后半组，否则容易漏掉实际支承件。
    for members in groups.values():
        n = len(members)
        if n > _MAX_GROUP:
            truncated = True
            continue
        marked = any(rows[i].get("role") in ("primary", "anchor") for i in members)
        if n < (3 if marked else 4):
            continue
        ids = np.array(members)
        length = sizes[ids]
        if not marked and length.max() < 1.8 * length.min():
            continue
        u, v = np.triu_indices(n, 1)
        dist = np.zeros((n, n))
        dist[u, v] = dist[v, u] = _gaps(low, high, ids[u], ids[v], epsilon)
        checked += len(u)
        core, *outside = _components(dist <= 0.02 * np.minimum.outer(length, length))
        if not outside or len(core) < 0.65 * n:
            continue
        base = ids[core]
        span = np.linalg.norm(high[base, :3].max(axis=0) - low[base, :3].min(axis=0))
        for cluster in outside:
            if len(cluster) > 2 or any(
                rows[members[k]].get("attachTo") is not None for k in cluster
            ):
                continue
            gaps = dist[np.ix_(cluster, core)]
            p, q = np.unravel_index(gaps.argmin(), gaps.shape)
            i, j = members[cluster[p]], members[core[q]]
            gap = gaps[p, q]
            # 过小可能是标记，过大或过远更像独立物体。未标明关系时仅提示。
            if 0.004 * span <= sizes[i] <= 0.6 * span and 0.03 * sizes[i] <= gap <= min(
                0.16 * span, 1.4 * sizes[i]
            ):
                record(i, j, gap, False)

    findings.sort(key=lambda f: (not f["explicit"], -f["ratio"], f["id"]))
    return {
        "checked": checked,
        "missing": missing,
        "skipped": len(nodes) - len(rows),
        "explicitDetached": explicit_count,
        "truncated": truncated or len(findings) > _MAX_FINDINGS,
        "detached": findings[:_MAX_FINDINGS],
    }
