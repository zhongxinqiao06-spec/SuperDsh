"""在单个实例的实际世界三角面上复核主轴、剖面及开口，不依赖图元声明。"""

from math import acos, degrees, pi

import numpy as np

from toolkits.studio_chat.creative_session import Record


def _principal(
    faces: np.ndarray, weights: np.ndarray, axis: np.ndarray, kind: str, issues: list[str]
) -> Record:
    # 对每个三角面精确积分二阶矩。相同平面再细分不会改变主轴，不以重复顶点计票。
    sums = faces.sum(axis=1)
    covariance = (
        sums.T @ (weights[:, None] * sums) + np.einsum("n,nij,nik->jk", weights, faces, faces)
    ) / 12
    values, directions = np.linalg.eigh(covariance)
    values = np.maximum(values, 0)
    index = 0 if kind == "normal" else 2
    measured = directions[:, index]
    if measured @ axis < 0:
        measured = -measured
    # 相近特征值构成可接受方向空间，例如扁圆盘的长向无法唯一确定，但法向仍清晰。
    tolerance = max(values[index] * 0.2, values[2] * 1e-6)
    eligible = abs(values - values[index]) <= tolerance
    alignment = float(np.linalg.norm(directions[:, eligible].T @ axis))
    angle = degrees(acos(min(1.0, alignment)))
    unique = int(eligible.sum()) == 1
    if kind != "free" and angle > 30:
        label = "扁面法向" if kind == "normal" else "长轴"
        issues.append(f"{label}偏转 {angle:.1f}°，请核对三维朝向")
    return {
        "kind": kind,
        "requested": axis.tolist(),
        "measured": measured.tolist() if unique and kind != "free" else None,
        "angle": round(angle, 3) if kind != "free" else None,
        "unique": unique and kind != "free",
        "variance": values.tolist(),
    }


def _sorted_faces(triangles: np.ndarray) -> np.ndarray:
    """同一主轴上的所有采样面共享端点次序和深度范围。"""
    order = np.argsort(triangles[:, :, 0], axis=1)
    return np.take_along_axis(triangles, order[:, :, None], axis=1)


def _intersection(faces: np.ndarray, level: float | np.ndarray) -> np.ndarray:
    """按面求交线。深度已排序，平面经过顶点时也保留实际轮廓。"""
    a, b, c = faces.transpose(1, 0, 2)
    # 最长轴向边总有交点，另一条边由中间顶点所在侧决定。
    d = np.where((b[:, :1] < level), c, a)

    def cross(left: np.ndarray, right: np.ndarray) -> np.ndarray:
        delta = right[:, :1] - left[:, :1]
        k = np.divide(level - left[:, :1], delta, out=np.zeros_like(delta), where=delta != 0)
        return left[:, 1:] + k * (right[:, 1:] - left[:, 1:])

    return np.stack([cross(a, c), cross(b, d)], axis=1)


def _sections(
    triangles: np.ndarray, sections: list[list[float]], issues: list[str]
) -> tuple[list[Record], float]:
    # 24 个均匀方向的支撑宽度，任意截面的直径低估至多 1-cos(π/48)。
    theta = np.arange(24) * pi / 24
    axes = np.stack([np.cos(theta), np.sin(theta)])
    samples = {float(s[0]) for s in sections} | set(np.linspace(0, 1, 17).tolist())
    # 把横向四个极值点所在的剖面一并实切，避免窄凸缘恰好落在两个均匀采样点之间。
    vertices = triangles.reshape(-1, 3)
    for k in (1, 2):
        samples.add(float(vertices[np.argmax(vertices[:, k]), 0]))
        samples.add(float(vertices[np.argmin(vertices[:, k]), 0]))
    ordered = _sorted_faces(triangles)
    levels = np.array(sorted(samples))
    low, high = np.full((len(levels), 24), np.inf), np.full((len(levels), 24), -np.inf)
    # 一次处理多个切面，限制临时交点与投影量。共面大平面可能同时覆盖全部切面。
    for first in range(0, len(ordered), 4096):
        block = ordered[first : first + 4096]
        planes, faces = np.nonzero(
            (block[:, 0, 0] <= levels[:, None]) & (levels[:, None] <= block[:, 2, 0])
        )
        for start in range(0, len(faces), 2048):
            index = planes[start : start + 2048]
            ends = _intersection(block[faces[start : start + 2048]], levels[index, None])
            projected = ends.reshape(-1, 2) @ axes
            offsets = np.r_[0, np.flatnonzero(np.diff(index)) + 1]
            active = index[offsets]
            low[active] = np.minimum(
                low[active], np.minimum.reduceat(projected, offsets * 2, axis=0)
            )
            high[active] = np.maximum(
                high[active], np.maximum.reduceat(projected, offsets * 2, axis=0)
            )
    values = np.maximum(0, (high - low).max(axis=1))
    widths = dict(zip(levels.tolist(), values.tolist(), strict=True))
    peak = max(widths.values())
    rows: list[Record] = []
    errors = []
    for p, expected in sections:
        actual = widths[p] / peak if peak > 0 else 0.0
        rows.append(
            {
                "position": float(p),
                "expected": float(expected),
                "actual": round(actual, 5),
                "width": widths[p],
            }
        )
        if abs(expected - actual) > 0.23:
            errors.append(f"{p:.0%}处实测{actual:.0%}，要求{expected:.0%}")
    if errors:
        issues.append("截面宽度偏差：" + "、".join(errors[:3]))
    return rows, peak


def _distance(segments: np.ndarray) -> float:
    """原点到投影线段集合的最短距离，平行视线的面也参与通道净空计算。"""
    a = segments[:, 0]
    v = segments[:, 1] - a
    d = np.sum(v * v, axis=1)
    u = np.divide(-np.sum(a * v, axis=1), d, out=np.zeros_like(d), where=d > 0)
    return float(np.min(np.linalg.norm(a + np.clip(u, 0, 1)[:, None] * v, axis=1)))


def _wall(segments: np.ndarray) -> tuple[float, float]:
    """合并每条真实交线在轴心所张的角区间。单侧立板、断开的侧壁不能证明环绕。"""
    if not len(segments):
        return 0.0, 0.0
    angles = np.arctan2(segments[:, :, 1], segments[:, :, 0])
    diff = (angles[:, 1] - angles[:, 0] + pi) % (2 * pi) - pi
    start = (angles[:, 0] + np.minimum(diff, 0)) % (2 * pi)
    stop = start + np.abs(diff)
    wrapped = stop > 2 * pi
    lo = np.r_[start, np.zeros(wrapped.sum())]
    hi = np.r_[np.minimum(stop, 2 * pi), stop[wrapped] - 2 * pi]
    order = np.argsort(lo)
    end = hi[order]
    left = np.maximum(lo[order], np.r_[0.0, np.maximum.accumulate(end)[:-1]])
    return float(np.maximum(end - left, 0).sum() / (2 * pi)), _distance(segments)


def _front(triangles: np.ndarray, x: float, y: float) -> float | None:
    """沿正轴向内投射，返回射线首个实际命中的轴向位置，不依赖面绕序。"""
    a, b, c = triangles.transpose(1, 0, 2)
    bx, by = (b[:, 1:] - a[:, 1:]).T
    cx, cy = (c[:, 1:] - a[:, 1:]).T
    dx, dy = x - a[:, 1], y - a[:, 2]
    det = bx * cy - by * cx
    valid = det != 0
    u = np.divide(dx * cy - dy * cx, det, out=np.zeros_like(det), where=valid)
    v = np.divide(bx * dy - by * dx, det, out=np.zeros_like(det), where=valid)
    inside = valid & (u >= -1e-8) & (v >= -1e-8) & (u + v <= 1 + 1e-8)
    if not inside.any():
        return None
    return float(np.max(((1 - u - v) * a[:, 0] + u * b[:, 0] + v * c[:, 0])[inside]))


def _cavity(triangles: np.ndarray, length: float, kind: str, issues: list[str]) -> Record:
    center = _front(triangles, 0, 0)
    # 轴心射线未命中且投影到全部三角形边界的最短距离为正，才能证明整段有净空。
    radius = 0.0
    if center is None:
        edges = np.stack([triangles[:, :, 1:], np.roll(triangles[:, :, 1:], -1, axis=1)], axis=2)
        radius = _distance(edges.reshape(-1, 2, 2))
    tolerance = float(np.max(np.abs(triangles[:, :, 1:]))) * 1e-5
    levels = []
    walls = []
    base = center if kind == "bowl" and center is not None else 0.0
    # 避开恰落在控制环上的共面切片。只记录开口一侧确有包围侧壁的区间。
    ordered = _sorted_faces(triangles)
    for fraction in (0.12501, 0.32501, 0.50001, 0.67501, 0.87501):
        p = base + (1 - base) * fraction
        mask = (ordered[:, 0, 0] <= p) & (p <= ordered[:, 2, 0])
        coverage, gap = _wall(_intersection(ordered[mask], p))
        levels.append({"position": p, "coverage": round(coverage, 5), "clearance": gap})
        if coverage >= 0.9999 and gap > tolerance:
            walls.append((p, gap))
    through = center is None and radius > tolerance and len(walls) >= 2
    depth = 0.0
    if center is not None and len(walls) >= 3 and walls[0][0] == levels[0]["position"]:
        lip, opening = walls[-1]
        # 至少一小片可见底面位于环壁后方，孤立细针或顶盖均不算凹腔。
        hits = [
            _front(triangles, opening * 0.15 * np.cos(t), opening * 0.15 * np.sin(t))
            for t in np.arange(6) * pi / 3
        ]
        floor = max([center, *(p for p in hits if p is not None)])
        if all(p is not None for p in hits):
            depth = max(0.0, lip - floor) * length
    bowl = depth > max(0.05 * length, tolerance)
    if kind == "through" and not through:
        issues.append("未测得贯穿孔，轴向通道受阻或缺少环绕侧壁")
    if kind == "bowl" and not bowl:
        issues.append("未测得正轴开口凹腔，请核对敞口方向、有效深度与侧壁")
    return {
        "kind": kind,
        "through": through,
        "bowl": bowl,
        "channelRadius": radius,
        "depth": depth,
        "centerHit": center,
        "wallLevels": levels,
    }


def probe_shape(
    faces: np.ndarray,
    axis: list[float],
    kind: str,
    sections: list[list[float]],
    cavity: str,
) -> Record:
    """按世界坐标实测单件。截面由负端排向正端，凹腔口沿朝正轴，贯穿孔不区分朝向。"""
    if kind not in ("long", "normal", "free") or cavity not in ("through", "bowl", "none", "open"):
        raise ValueError("主轴或空腔类型无效")
    points = np.asarray(faces, dtype=float)
    vector = np.asarray(axis, dtype=float)
    if (
        points.ndim != 3
        or points.shape[1:] != (3, 3)
        or not len(points)
        or not np.isfinite(points).all()
        or vector.shape != (3,)
        or not np.isfinite(vector).all()
        or np.linalg.norm(vector) < 1e-9
        or len(sections) > 64
        or any(len(pair) != 2 or any(not 0 <= v <= 1 for v in pair) for pair in sections)
    ):
        raise ValueError("三角面、主轴或截面规格无效")
    vector = vector / np.linalg.norm(vector)
    weights = np.linalg.norm(
        np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0]), axis=1
    )
    if weights.sum() <= 0:
        raise ValueError("无可测量的非退化面")
    if np.any(weights == 0):
        valid = weights > 0
        points, weights = points[valid], weights[valid]
    weights /= weights.sum()
    center = weights @ points.mean(axis=1)
    local = points - center
    issues: list[str] = []
    principal = _principal(local, weights, vector, kind, issues)
    transverse = np.cross(vector, np.eye(3)[np.argmin(abs(vector))])
    transverse /= np.linalg.norm(transverse)
    frame = np.column_stack([vector, transverse, np.cross(vector, transverse)])
    coords = local @ frame
    along = coords[:, :, 0]
    length = float(np.ptp(along))
    rows: list[Record] = []
    opening: Record = {"kind": cavity}
    peak = 0.0
    if length <= 1e-8:
        if sections or cavity != "none":
            issues.append("轴向跨度不足，无法确认截面或空腔")
    else:
        along[:] = (along - along.min()) / length
        # 渲染几何以 float32 存放，平端在世界空间旋转后存在量化误差。只在数值
        # 精度范围内将共面的端点归并，否则平盖会在 0% 或 100% 处被误判成单个尖点。
        epsilon = min(
            0.001, 8 * float(np.finfo(np.float32).eps) * float(np.abs(points).max()) / length
        )
        along[along < epsilon] = 0
        along[along > 1 - epsilon] = 1
        if sections:
            rows, peak = _sections(coords, sections, issues)
        # 有壁敞口体可能收颈或偏心，空腔由 shell_report 独立复验，不能套用碗形的轴心判据。
        if cavity in ("through", "bowl"):
            opening = _cavity(coords, length, cavity, issues)
    return {
        "issues": issues,
        "axis": principal,
        "length": length,
        "maxWidth": peak,
        "sections": rows,
        "cavity": opening,
    }
