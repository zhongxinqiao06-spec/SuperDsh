"""有向骨段的双端逆解和包络碰撞测距，单位沿用 Flash 设计坐标。"""

from math import sqrt

import numpy as np

from toolkits.studio_chat.scene_contacts import _Array


def _unit(v: _Array, fallback: _Array) -> _Array:
    size = float(np.linalg.norm(v))
    return v / size if size > 1e-10 else fallback


def _normal(axis: _Array, guide: _Array) -> _Array:
    # 两球相交为圆，首选朝向原姿态或模型给定的弯曲一侧。共线时选最稳定的正交基。
    y = np.eye(3)[int(np.argmin(abs(axis)))]
    p = y - axis * (y @ axis)
    return _unit(guide - axis * (axis @ guide), p / np.linalg.norm(p))


def _reach(lengths: _Array) -> tuple[float, float]:
    total = float(lengths.sum())
    return max(0.0, 2 * float(lengths.max()) - total), total


def reach_path(
    origin: _Array, goal: _Array, lengths: _Array, axes: _Array, centers: _Array
) -> tuple[_Array, str]:
    """在球壳交集上逐节取最接近设计方向的点，固定节长。不可达时返回边界姿态与冲突。"""
    point = origin.copy()
    distance = float(np.linalg.norm(goal - origin))
    low, high = _reach(lengths)
    defect = ""
    if distance < low - 1e-7 or distance > high + 1e-7:
        defect = f"首尾距离 {distance:.7g} 不在可达区间 [{low:.7g}, {high:.7g}]，请修改端点或节长"
    delta = _unit(goal - origin, axes[0])
    if distance >= high - 1e-10 or (low > 0 and distance <= low + 1e-10):
        signs = np.ones_like(lengths)
        if distance < high - 1e-10:
            signs *= -1
            signs[lengths.argmax()] = 1
        return origin + np.vstack(
            (np.zeros(3), np.cumsum(signs * lengths)[:, None] * delta)
        ), defect

    points = [point]
    for i, length in enumerate(lengths):
        line = goal - point
        d = float(np.linalg.norm(line))
        preferred = axes[i]
        if i == len(lengths) - 1:
            new = point + length * _unit(line, preferred)
        elif d <= 1e-10:
            new = point + preferred * length
        else:
            direction = line / d
            rmin, rmax = _reach(lengths[i + 1 :])
            lo = max(abs(d - length), rmin)
            hi = min(d + length, rmax)
            # 在可达距离带内选择与原轴长投影最接近的半径，不放宽终端约束。
            r = min(hi, max(lo, float(np.linalg.norm(line - preferred * length))))
            along = (length**2 + (d - r) * (d + r)) / (2 * d)
            side = sqrt(max(0.0, (length - along) * (length + along)))
            elbow = preferred - direction * (direction @ preferred)
            if np.linalg.norm(elbow) < 1e-9:
                elbow = centers[i] - point
            new = point + along * direction + side * _normal(direction, elbow)
        points.append(new)
        point = new
    return np.asarray(points), defect


def separation(a: _Array, b: _Array) -> tuple[float, _Array]:
    """线段间最短距离与从 B 指向 A 的退让方向。重合时选公共法线。

    参照 PositionBasedDynamics.cpp 的 solve_EdgeEdgeDistanceConstraint。
    约束极值在内点或四条边之一，平行时只需检验边，无需分别裁剪两个无限直线参数。
    """
    u, v = a[1] - a[0], b[1] - b[0]
    w = a[0] - b[0]
    uu, uv, vv, uw, vw = (float(x @ y) for x, y in ((u, u), (u, v), (v, v), (u, w), (v, w)))
    if min(uu, vv) < 1e-20:
        raise ValueError("不能测量零长骨段")
    near = [w + s * u - min(1.0, max(0.0, (vw + s * uv) / vv)) * v for s in (0.0, 1.0)]
    near.extend(w + min(1.0, max(0.0, (t * uv - uw) / uu)) * u - t * v for t in (0.0, 1.0))
    det = uu * vv - uv * uv
    if det > 1e-13 * uu * vv:
        s, t = (uv * vw - vv * uw) / det, (uu * vw - uv * uw) / det
        if 0 <= s <= 1 and 0 <= t <= 1:
            near.append(w + s * u - t * v)
    ds = min(near, key=lambda x: float(x @ x))
    distance = float(np.linalg.norm(ds))
    if distance > 1e-10:
        return distance, ds / distance
    common = np.cross(u, v)
    return distance, _unit(common, _normal(u / sqrt(uu), w))
