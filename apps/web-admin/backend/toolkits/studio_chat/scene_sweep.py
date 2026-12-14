"""沿空间曲线放样。中心线、截面和滚转在物件局部空间计算，切换机位不会改变几何。"""

import numpy as np
from numpy.typing import NDArray

type _Array = NDArray[np.float64]
type _Output = NDArray[np.float32]


def _unit(values: _Array) -> _Array:
    length = np.linalg.norm(values, axis=-1, keepdims=True)
    if np.any(length < 1e-12):
        raise ValueError("放样切线或截面方向退化")
    return values / length


def _interpolate(nodes: _Array, steps: int) -> tuple[_Array, _Array, _Array]:
    # 向心 Catmull-Rom 中心线避免疏密不一的控制点在短区间内产生过冲。
    chord = np.linalg.norm(np.diff(nodes[:, :3], axis=0), axis=1)
    if np.any(chord < 1e-6):
        raise ValueError("路径不能有相邻重合的控制点")
    intervals = np.sqrt(chord)[:, None]
    slope = np.diff(nodes, axis=0) / intervals
    tangent = np.empty_like(nodes)
    tangent[0], tangent[-1] = slope[0], slope[-1]
    a, b = intervals[:-1], intervals[1:]
    tangent[1:-1, :3] = (b * slope[:-1, :3] + a * slope[1:, :3]) / (a + b)
    # 两个半径独立使用保形 Hermite 插值，单调区间按加权调和平均定斜率，
    # 极值处斜率为零。不会在相邻正半径间意外穿过轴线。
    left, right = slope[:-1, 3:], slope[1:, 3:]
    tangent[1:-1, 3:] = np.divide(
        (3 * (a + b)) * left * right,
        (a + 2 * b) * right + (2 * a + b) * left,
        out=np.zeros_like(left),
        where=left * right > 0,
    )
    positions = np.arange((len(nodes) - 1) * steps + 1)
    idx = np.minimum(positions // steps, len(nodes) - 2)
    u = ((positions - idx * steps) / steps)[:, None]
    d0, d1 = tangent[idx] * intervals[idx], tangent[idx + 1] * intervals[idx]
    delta = nodes[idx + 1] - nodes[idx]
    c2, c3 = 3 * delta - 2 * d0 - d1, d0 + d1 - 2 * delta
    curve = nodes[idx] + u * (d0 + u * (c2 + u * c3))
    curve[::steps] = nodes
    direction = d0 + u * (2 * c2 + 3 * u * c3)
    distance = np.linalg.norm(np.diff(curve[:, :3], axis=0), axis=1)
    if np.any(distance < 1e-9):
        raise ValueError("放样路径采样点重合")
    return curve, _unit(direction[:, :3]), np.r_[0.0, np.cumsum(distance)]


def _frame(
    tangent: _Array, arc: _Array, axis: list[float] | None, twist: float
) -> tuple[_Array, _Array]:
    # 平行移动初始基向量，沿相邻切线间的最小旋转传播。与固定上向量取叉积相比，
    # 曲线经过竖直方向、直线段、拐点时，椭圆截面不会突然翻转。
    basis = (
        np.asarray(axis, dtype=np.float64)
        if axis is not None
        else np.eye(3)[np.argmin(np.abs(tangent[0]))]
    )
    first = np.empty_like(tangent)
    first[0] = _unit(basis - (basis @ tangent[0]) * tangent[0])
    denom = 1 + np.sum(tangent[:-1] * tangent[1:], axis=1)
    if np.any(denom < 1e-6):
        raise ValueError("相邻切线反向，请调整路径控制点")
    bisectors = (tangent[:-1] + tangent[1:]) / denom[:, None]
    for i, bisector in enumerate(bisectors):
        # 上一帧基向量垂直于上一切线，最小旋转可化为沿两切线角平分线的投影修正。
        prev = first[i]
        first[i + 1] = prev - (prev @ tangent[i + 1]) * bisector
    first = _unit(first)
    second = np.cross(tangent, first)
    angle = np.deg2rad(twist) * arc[:, None] / arc[-1]
    if np.max(np.abs(np.diff(angle, axis=0))) >= np.pi * 0.5:
        raise ValueError("相邻截面滚转过大，请增加 steps 或减少 twist")
    c, s = np.cos(angle), np.sin(angle)
    return c * first + s * second, c * second - s * first


def sweep(
    sections: list[list[float]],
    *,
    axis: list[float] | None,
    twist: float,
    segments: int,
    steps: int,
    caps: bool,
    triangle_limit: int,
    round_start: bool = False,
    round_end: bool = False,
) -> tuple[_Output, _Output]:
    """构建连续椭圆环带及平滑法线。收尖端使用三角扇，普通端面单独构建硬边。"""
    nodes = np.asarray(sections, dtype=np.float64)
    radius = nodes[:, 3:]
    tips = (radius == 0).all(axis=1)
    if (
        np.any(radius < 0)
        or np.any((radius == 0).any(axis=1) != tips)
        or np.any(tips[1:-1])
        or tips.all()
    ):
        raise ValueError("放样半径须为正数，仅首尾可用两个零同时收尖")
    # 非零端面沿切线补一个极点，半轴不超过端部最小半径，保持现有截面不变。
    for rounded, signum in ((round_start, 1), (round_end, -1)):
        ordered = nodes[::signum]
        if rounded and min(ordered[0, 3:]) > 0:
            vector = ordered[0, :3] - ordered[1, :3]
            pole = ordered[0, :3] + _unit(vector) * min(ordered[0, 3:])
            nodes = np.vstack((np.r_[pole, 0.0, 0.0], ordered))[::signum]
    tips = (nodes[:, 3:] == 0).all(axis=1)
    poles = int(tips.sum())
    if round_start or round_end:
        steps = max(steps, 4)
    bands = (len(nodes) - 1) * steps
    if (2 * bands - poles + (2 - poles if caps else 0)) * segments > triangle_limit:
        raise ValueError("放样网格面数超限，请降低 steps 或 segments")
    curve, tangent, arc = _interpolate(nodes, steps)
    # 对端点使用椭圆弧长参数。半径相对轴向位置呈平方根增长，端点法线沿轴线。
    for rounded, side in ((round_start, 1), (round_end, -1)):
        if rounded:
            section = curve[::side][: steps + 1]
            f = np.linspace(0.0, 1.0, steps + 1)[:, None]
            section[:, 3:] = section[-1, 3:].copy() * np.sqrt(f * (2 - f))
    first, second = _frame(tangent, arc, axis, twist)
    angle = np.arange(segments)[:, None] * (2 * np.pi / segments)
    u = (first * curve[:, 3:4])[:, None]
    v = (second * curve[:, 4:5])[:, None]
    rings = curve[:, None, :3] + u * np.cos(angle) + v * np.sin(angle)
    angular = -u * np.sin(angle) + v * np.cos(angle)
    along = np.gradient(rings, arc, axis=0)
    directions = np.cross(angular, along)
    if tips[0]:
        directions[0] = -tangent[0]
    if tips[-1]:
        directions[-1] = tangent[-1]
    normals = _unit(directions)
    current = np.arange(bands * segments).reshape(-1, segments)
    following = np.roll(current, -1, axis=1)
    lower = np.stack([current, following, current + segments], axis=-1)
    upper = np.stack([following, following + segments, current + segments], axis=-1)
    faces = np.concatenate([lower[int(tips[0]) :], upper[: bands - int(tips[-1])]]).reshape(-1, 3)
    triangles = [rings.reshape(-1, 3)[faces]]
    shading = [normals.reshape(-1, 3)[faces]]
    for end, sign in ((0, -1), (-1, 1)):
        if not caps or tips[end]:
            continue
        edge = rings[end]
        center = np.broadcast_to(curve[end, :3], edge.shape)
        cap = np.stack((center, edge, np.roll(edge, -sign, axis=0)), axis=1)
        triangles.append(cap)
        shading.append(np.broadcast_to(sign * tangent[end], cap.shape))
    geometry = np.concatenate(triangles).astype(np.float32)
    cross = np.cross(geometry[:, 1] - geometry[:, 0], geometry[:, 2] - geometry[:, 0])
    if np.any(np.all(cross == 0, axis=1)):
        raise ValueError("放样表面退化，请检查路径间距和截面半径")
    return geometry, np.concatenate(shading).astype(np.float32)
