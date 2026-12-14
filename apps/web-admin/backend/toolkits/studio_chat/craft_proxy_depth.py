"""以设计截面生成分段椭圆柱并在三个正交相机下测深，不创建交付网格或占用渲染预算。"""

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from toolkits.studio_chat.craft_targets import FormTarget
from toolkits.studio_chat.creative_session import Record

type Vector = NDArray[np.float64]
_SIDE = 96
# 主视、斜侧和另一侧偏高背视，相机从固定方向看向主体，整体等比缩放不改变取景。
_VIEWS = ((0.0, 0.0, 1.0), (1.0, 0.25, 0.5), (-0.75, 0.45, -1.0))


@dataclass(frozen=True)
class Body:
    """以世界坐标有向端点、截面系和归一化剖面表示一个可独立定位的单件。"""

    start: Vector
    end: Vector
    axis: Vector
    length: float
    sides: Vector
    radii: Vector
    profile: Vector

    @property
    def width(self) -> float:
        """内接截面圆的最大半径，碰撞只利用可确定的内核。"""
        return float(self.radii.min())


def _vector(raw: object, n: int) -> Vector:
    if (
        not isinstance(raw, (list, tuple, np.ndarray))
        or (isinstance(raw, np.ndarray) and raw.ndim != 1)
        or len(raw) != n
    ):
        raise ValueError(f"预建模需要 {n} 个坐标")
    if any(
        isinstance(x, (bool, np.bool_)) or not isinstance(x, (int, float, np.integer, np.floating))
        for x in raw
    ):
        raise ValueError("预建模坐标只能是实数")
    try:
        v = np.asarray(raw, dtype=float)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("预建模坐标无效") from None
    if v.shape != (n,) or not np.isfinite(v).all() or np.abs(v).max() > 1e9:
        raise ValueError("预建模坐标须有限且在可计算范围内")
    return v


def body(form: FormTarget, pose: Record) -> Body:
    """固定首尾与横截面的局部系，和放样器共用沿 XY 截向的第一半径。"""
    if not isinstance(pose, dict):
        raise ValueError(f"{form.id} 缺少骨架定位")
    p = _vector(pose.get("start"), 3)
    q = _vector(pose.get("end"), 3)
    r = _vector(pose.get("radius"), 2)
    length = float(np.linalg.norm(q - p))
    if length < 1e-8 or r.min() < 1e-8:
        raise ValueError(f"{form.id} 预建模轴长或半径退化")
    axis = (q - p) / length
    horizontal = np.array([-axis[1], axis[0], 0.0])
    norm = float(np.linalg.norm(horizontal))
    horizontal = horizontal / norm if norm >= 1e-8 else np.array([1.0, 0.0, 0.0])
    return Body(
        p,
        q,
        axis,
        length,
        np.stack([horizontal, np.cross(axis, horizontal)]),
        r,
        np.asarray(form.sections),
    )


def _raster(piece: Body, view: Vector, origin: Vector, pitch: float) -> Vector:
    # 射线按物体局部椭圆归一化。参考 PBRT Cylinder 的径向二次式，在轴向分段平面截断，
    # 同时覆盖光线平行于轴、平行于端面、拐点及两个端盖。每件仅采样屏幕包围矩形。
    depth = np.full((_SIDE, _SIDE), -np.inf)
    points = (np.stack((piece.start, piece.end)) - origin) @ view.T
    extent = np.linalg.norm((piece.sides * piece.radii[:, None]) @ view[:2].T, axis=0)
    x0, y0 = np.maximum(
        0, np.floor((points[:, :2].min(axis=0) - extent) / pitch + _SIDE / 2).astype(int)
    )
    x1, y1 = np.minimum(
        _SIDE, np.ceil((points[:, :2].max(axis=0) + extent) / pitch + _SIDE / 2).astype(int)
    )
    if x0 >= x1 or y0 >= y1:
        return depth
    yy, xx = np.mgrid[y0:y1, x0:x1]
    x, y = (
        (xx + 0.5 - _SIDE / 2) * pitch - points[0, 0],
        (yy + 0.5 - _SIDE / 2) * pitch - points[0, 1],
    )
    sides = (piece.sides @ view.T) / piece.radii[:, None]
    rx = sides[0, 0] * x + sides[0, 1] * y
    ry = sides[1, 0] * x + sides[1, 1] * y
    dx, dy = sides[:, 2]
    a = dx * dx + dy * dy
    u, v, w = piece.axis @ view.T
    height = u * x + v * y
    # 取相邻站中点为分界，保留设计采样站相对半径，等截面仅需一层。
    widths = piece.profile[:, 1]
    if np.ptp(widths) < 1e-9:
        widths = widths[:1]
        edges = np.array([0.0, piece.length])
    else:
        t = piece.profile[:, 0]
        edges = np.concatenate(([0.0], (t[1:] + t[:-1]) / 2, [1.0])) * piece.length
    widths = widths[:, None, None]
    near, far = edges[:-1, None, None], edges[1:, None, None]
    if abs(w) < 1e-12:
        active = (height >= near) & (height <= far)
        first, last = np.where(active, -np.inf, np.inf), np.where(active, np.inf, -np.inf)
    else:
        t0, t1 = (near - height) / w, (far - height) / w
        first, last = np.minimum(t0, t1), np.maximum(t0, t1)
    if abs(w) > 1 - 1e-14 and a * piece.length**2 < 1e-16:
        valid = rx**2 + ry**2 <= widths**2
    else:
        # 横向平面中到射线的平方距离由二维叉积给出，避开近切线时的平方差。
        tmid = -(rx * dx + ry * dy) / a
        delta = widths**2 - (rx * dy - ry * dx) ** 2 / a
        span = np.sqrt(np.maximum(0.0, delta) / a)
        first = np.maximum(first, tmid - span)
        last = np.minimum(last, tmid + span)
        valid = (delta >= 0) & (first <= last)
    depth[y0:y1, x0:x1] = np.max(np.where(valid, last, -np.inf), axis=0) + points[0, 2]
    return depth


def visibility(bodies: dict[str, Body], opaque: set[str]) -> tuple[Record, Record, Record]:
    """同机位单件覆盖与组合深度直接比较。像素太少返回未知，深度并列不依遍历次序遮挡。"""
    seen: Record = {k: [] for k in bodies}
    sizes: Record = {k: [] for k in bodies}
    blockers: Record = {k: [] for k in bodies}
    if not bodies:
        return seen, sizes, blockers
    keys = list(bodies)
    bounds = np.stack(
        [
            point + sign * b.radii.max()
            for b in bodies.values()
            for point in (b.start, b.end)
            for sign in (-1, 1)
        ]
    )
    center = (bounds.min(axis=0) + bounds.max(axis=0)) / 2
    pitch = float(np.linalg.norm(np.ptp(bounds, axis=0))) / (_SIDE - 2)
    for position in _VIEWS:
        eye = np.array(position)
        eye /= np.linalg.norm(eye)
        right = np.cross([0.0, 1.0, 0.0], eye)
        right /= np.linalg.norm(right)
        view = np.stack((right, np.cross(eye, right), eye))
        layers = np.stack([_raster(b, view, center, pitch) for b in bodies.values()])
        cover = layers.copy()
        for i, key in enumerate(keys):
            if key not in opaque:
                cover[i] = -np.inf
        nearest = np.max(cover, axis=0)
        owner = np.argmax(cover, axis=0)
        for i, key in enumerate(keys):
            mask = np.isfinite(layers[i])
            count = int(mask.sum())
            lost = mask & (nearest > layers[i] + pitch * 0.02)
            sizes[key].append(count)
            seen[key].append(round(1 - float(lost.sum()) / count, 5) if count >= 8 else None)
            blockers[key].append(
                keys[int(np.bincount(owner[lost]).argmax())] if lost.any() else None
            )
    return seen, sizes, blockers
