"""以当前姿态的实际三角面计算尺度、主轴与分离下界，不推断零件的语义用途。"""

from itertools import product

import numpy as np

from toolkits.studio_chat.creative_session import Record

# 三轴、面对角线、体对角线及斜向补样。投影到单位方向的非交叠距离不大于三维间距。
_DIRECTIONS = np.array(
    [v for v in product(range(-2, 3), repeat=3) if v > (0, 0, 0) and 1 in map(abs, v)],
    dtype=np.float32,
).T
_DIRECTIONS /= np.linalg.norm(_DIRECTIONS, axis=0)


def _shape(faces: np.ndarray) -> Record:
    # 均匀三角面上重心坐标二阶矩对角为 1/6，非对角为 1/12。
    # 按面积积分，防止局部加密的细节改变整件主轴和重心。
    t = faces.astype(float)
    area = np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1) / 2
    total = float(area.sum())
    if total <= 0:
        raise ValueError("主体构件没有非退化三角面")
    weights = area / total
    center = weights @ t.mean(axis=1)
    t -= center
    sums = t.sum(axis=1)
    moment = t.transpose(0, 2, 1) @ t + sums[:, :, None] * sums[:, None, :]
    eigen, axes = np.linalg.eigh((weights[:, None, None] * moment).sum(axis=0) / 12)
    spans = np.ptp(t.reshape(-1, 3) @ axes, axis=0)
    order = np.argsort(-spans)
    axis = axes[:, order[0]]
    if axis[np.argmax(abs(axis))] < 0:
        axis = -axis
    return {
        "center": center.round(5).tolist(),
        "axis": axis.round(5).tolist(),
        "axisConfidence": round(float(1 - eigen[1] / max(eigen[2], 1e-18)), 4),
        "spans": spans[order].round(6).tolist(),
        "area": total,
    }


def surface_separation(groups: list[np.ndarray]) -> np.ndarray:
    """沿空间最长轴递归细分整张面片集合，逐簇求分离下界。重叠或无分离证据时保持未知。"""
    if len(groups) == 1:
        return np.full((1, 1), np.inf)
    lower, upper, owner = [], [], []
    count = sum(map(len, groups))
    # 每个三角面完整保留在一个簇内。约束簇总量，避免按全网格面数平方增长。
    leaf = max(2, (count + 383) // 384)
    for i, faces in enumerate(groups):
        xyz = faces.mean(axis=1)
        directions = faces @ _DIRECTIONS
        low, high = directions.min(axis=1), directions.max(axis=1)
        todo = [np.arange(len(faces))]
        while todo:
            idx = todo.pop()
            if len(idx) > leaf:
                centers = xyz[idx]
                axis = np.ptp(centers, axis=0).argmax()
                mid = len(idx) // 2
                split = idx[np.argpartition(centers[:, axis], mid)]
                todo.extend((split[:mid], split[mid:]))
            else:
                lower.append(low[idx].min(axis=0))
                upper.append(high[idx].max(axis=0))
                owner.append(i)
    lo, hi = np.array(lower), np.array(upper)
    result = np.full((len(groups), len(groups)), np.inf)
    starts = np.searchsorted(owner, np.arange(len(groups)))
    # 一维区间空隙取各方向最大下界，再取两零件所有面簇对的最小值。
    for start in range(0, len(lo), 32):
        rows = slice(start, start + 32)
        gaps = np.maximum((lo[rows, None] - hi).max(axis=2), (lo - hi[rows, None]).max(axis=2))
        np.minimum.at(result, owner[rows], np.minimum.reduceat(gaps, starts, axis=1))
    np.fill_diagonal(result, np.inf)
    return np.maximum(0, result)


def measure_geometry(
    parts: list[Record], groups: list[np.ndarray]
) -> tuple[Record, list[list[str]]]:
    """构建可能相接的连通组，保留每组与其余组之间的保守间距。"""
    all_faces = np.concatenate(groups)
    shape = _shape(all_faces)
    scale = float(np.linalg.norm(np.ptp(all_faces.reshape(-1, 3), axis=0)))
    shape["diagonal"] = scale
    gaps = surface_separation(groups) / scale
    # 世界坐标较大时，间距需超出输入 float32 的舍入容差才算分离。
    tolerance = max(1e-5, 12 * np.finfo(np.float32).eps * float(np.abs(all_faces).max()) / scale)
    for index, (row, faces) in enumerate(zip(parts, groups, strict=True)):
        metrics = shape if len(parts) == 1 else _shape(faces)
        row.update(metrics)
        row["areaShare"] = round(metrics["area"] / shape["area"], 6)
        row["lengthShare"] = round(metrics["spans"][0] / scale, 5)
        row["views"] = []
        row["possibleContacts"] = [parts[j]["id"] for j in np.flatnonzero(gaps[index] <= tolerance)]
    components: list[list[str]] = []
    remaining = set(range(len(parts)))
    while remaining:
        todo = [min(remaining)]
        group: set[int] = set()
        while todo:
            i = todo.pop()
            if i in remaining:
                remaining.remove(i)
                group.add(i)
                todo.extend(np.flatnonzero(gaps[i] <= tolerance).tolist())
        components.append([parts[j]["id"] for j in sorted(group)])
        lower = float(
            gaps[sorted(group)][:, sorted(set(range(len(parts))) - group)].min(initial=np.inf)
        )
        for i in group:
            parts[i]["gapShare"] = round(lower, 6) if np.isfinite(lower) else 0.0
    return shape, components
