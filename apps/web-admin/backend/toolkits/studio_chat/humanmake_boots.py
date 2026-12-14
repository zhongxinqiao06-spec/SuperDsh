"""在 hm08 静止足部拟合包头鞋与短靴，双足各自刚性绑定，保持鞋底和鞋带的相对位置。"""

import numpy as np

from toolkits.studio_chat.humanmake_garment import Points
from toolkits.studio_chat.humanmake_portrait import Surfaces


def _join(a: Points, b: Points) -> Points:
    """从鞋底向上按环序缝合。环的零相位位于鞋尖。"""
    c, d = np.roll(a, -1, axis=0), np.roll(b, -1, axis=0)
    return np.stack((a, c, b, c, d, b), axis=1).reshape(-1, 3, 3)


def _cap(ring: Points) -> Points:
    center = np.broadcast_to(ring.mean(axis=0), ring.shape)
    return np.stack((ring, center, np.roll(ring, -1, axis=0)), axis=1)


def _lace(ring: Points, width: float, skew: float) -> Points:
    # 沿实际脚背的五个采样点弯折窄带。端头埋入鞋身以模拟穿过鞋眼。
    path = ring[[-2, -1, 0, 1, 2]].copy()
    path[:, 1] += np.linspace(-skew, skew, len(path))
    path[:, 2] += [-0.06, 0.027, 0.031, 0.027, -0.06]
    corners = np.array(
        [[0, width, 0.018], [0, -width, 0.018], [0, -width, -0.04], [0, width, -0.04]]
    )
    tube = path[:, None, :] + corners
    ends = [[0, 2, 1], [0, 3, 2]]
    return np.concatenate(
        [
            tube[0][ends],
            *(_join(a, b) for a, b in zip(tube[:-1], tube[1:], strict=True)),
            tube[-1][ends][:, ::-1],
        ]
    )


def _left(style: str) -> Surfaces:
    # 坐标采用原始网格单位，足踝关节在 (2.1962,-7.44785,-0.0091)。
    # 裤脚按原网格三角面中心裁剪，踝部逆变换后的最高残边约 -6.84；
    # 即使算上鞋口内翻的深度，最低鞋口也必须盖住这条残边。
    top = {"jacket": -6.46, "sport": -6.70, "knit": -6.745}[style]
    sport = style == "sport"
    boot = style == "jacket"
    angle = np.linspace(0, 2 * np.pi, 16, endpoint=False)
    u, w = np.sin(angle), np.cos(angle)

    def section(y: float, rx: float, back: float, toe: float, shift: float = 0.0) -> Points:
        # 脚掌比脚跟更宽，大趾侧略向内收，长轴的前半段微微翘起。
        long = np.clip((toe - 0.65) / 1.33, 0, 1)
        z = (toe + back) / 2 + (toe - back) * w / 2
        x = rx * u * (1 + long * (0.22 * u**2 + 0.19 * w))
        x += 2.1962 + shift - long * 0.14 * np.maximum(w, 0) ** 2
        rise = long * (0.13 if sport else 0.085) * np.maximum(w, 0) ** 4
        return np.column_stack((x, y + rise, z))

    outsole = -8.30
    line = -8.025 if sport else -8.095
    rings = [
        section(outsole, 0.425, -0.56, 1.93),
        section(outsole + 0.058, 0.455, -0.595, 2.005),
        section(line - 0.055, 0.462, -0.60, 2.035),
        section(line, 0.445, -0.585, 2.015),
        section(line + 0.03, 0.426, -0.575, 1.995),
        section(-7.87, 0.425, -0.57, 1.96),
        section(-7.75, 0.42, -0.56, 1.76),
        section(-7.63, 0.43, -0.54, 1.33),
        section(-7.50, 0.45, -0.535, 1.02),
        section(-7.36, 0.46, -0.53, 0.814),
        section(-7.20, 0.47, -0.535, 0.695),
        section(-7.065, 0.48, -0.532, 0.616, -0.012),
        section(top - 0.10, 0.506, -0.55, 0.578, -0.035),
        section(top - 0.022, 0.528, -0.566, 0.586, -0.04),
        section(top, 0.482, -0.516, 0.544, -0.04),
        section(top - 0.063, 0.315, -0.33, 0.355, -0.04),
    ]
    groups: Surfaces = {
        "sole": [_cap(rings[0])],
        "boots": [_cap(rings[-1])[:, ::-1]],
        "belt": [],
        "edge": [],
    }
    for i, (a, b) in enumerate(zip(rings[:-1], rings[1:], strict=True)):
        material = "boots"
        if i <= 1:
            material = "sole"
        elif i == 2 or (sport and i == 5):
            material = "edge"
        elif i in (12, 13):
            material = "belt" if boot else "edge"
        groups[material].append(_join(a, b))
    for k in range(7, 12 if boot else 11):
        groups["edge"].append(_lace(rings[k], 0.016 if boot else 0.021, 0.012 * (-1) ** k))
    return groups


def footwear(frames: dict[str, Points], outfit: str) -> Surfaces:
    """按服装选择鞋型。输入为从静止空间至姿态空间的双脚矩阵，输出为各材质的三角面。"""
    left = _left(outfit)
    output: Surfaces = {}
    for side in ("L", "R"):
        frame = frames["foot." + side]
        for name, batches in left.items():
            if not batches:
                continue
            tri = np.concatenate(batches)
            if side == "R":
                tri = tri[:, ::-1] * [-1, 1, 1]
            output.setdefault(name, []).append(tri @ frame[:3, :3].T + frame[:3, 3])
    return output
