"""在静止鞋面定义抓点，成模后用双指表面复测并生成有厚度且连续的鞋带。"""

from collections.abc import Mapping

import numpy as np

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.humanmake_garment import Points


def _sign(key: str) -> int:
    return 1 if key.endswith(".L") else -1


def lace_targets(contacts: Mapping[str, str]) -> dict[str, list[float]]:
    """在鞋面两侧分配拉出空间；同一只脚上的两只手不会争同一点。"""
    return {
        h: [2.10 * _sign(f) + 0.75 * _sign(h), -6.80, 1.59]
        for h, f in contacts.items()
        if f in ("foot.L", "foot.R")
    }


def _unit(v: Points) -> Points:
    return v / max(float(np.linalg.norm(v)), 1e-9)


def _tube(path: Points, normal: Points, radius: float) -> Points:
    # 沿切线平行传输截面，在两端封口；抓点截面的两侧各有一个顶点对准指腹。
    tangent = np.gradient(path, axis=0)
    rings = []
    angle = np.arange(6)[:, None] * np.pi / 3
    for p, d in zip(path, tangent, strict=True):
        axis = _unit(d)
        normal = _unit(normal - axis * (normal @ axis))
        rings.append(p + radius * (np.cos(angle) * normal + np.sin(angle) * np.cross(axis, normal)))
    r = np.asarray(rings)
    s = np.roll(r, -1, axis=1)
    sides = np.stack((r[:-1], s[:-1], r[1:], s[:-1], s[1:], r[1:]), axis=2)
    cap = [[0, i, i + 1] for i in range(1, 5)]
    return np.concatenate((sides.reshape(-1, 3, 3), r[0][cap][:, ::-1], r[-1][cap]))


def pull_laces(
    grips: Mapping[str, str], frames: dict[str, Points], joints: Record, sizes: Points
) -> tuple[list[Points], Record]:
    """实际生成鞋眼到指腹再到自由端的绳。只在允许的拉出范围内连接，不用无限伸长掩盖不可达。"""
    patches: list[Points] = []
    report: Record = {}
    for hand, foot in grips.items():
        side = hand[-1]
        frame = frames[foot]

        def world(local: list[float], frame: Points = frame) -> Points:
            return frame[:3, :3] @ local + frame[:3, 3]

        request = world(lace_targets({hand: foot})[hand])
        eye = world([2.16 * _sign(foot) + 0.17 * _sign(hand), -7.18, 0.632])
        a, b = [np.asarray(joints[name + "." + side]) for name in ("thumbTip", "indexTip")]
        pinch = (a + b) / 2
        error = float(np.linalg.norm((pinch - request) * sizes)) * 10
        width = float(np.linalg.norm((a - b) * sizes)) * 10
        span = float(np.linalg.norm((pinch - eye) * sizes)) * 10
        n = _unit(a - b)
        along = pinch - eye
        axis = _unit(along - n * (along @ n))
        radius = 0.025
        valid = (
            error <= 3.5
            and 0.2 <= width <= 0.85
            and 4 <= span <= 24
            and np.linalg.norm(axis) > 0.99
        )
        stats = dict(
            foot=foot,
            anchorErrorCm=round(error, 3),
            pinchGapCm=round(width, 3),
            pullCm=round(span, 3),
            contact=False,
        )
        report[hand] = stats
        if not valid:
            continue
        direction = axis * 0.16
        start = np.asarray([eye, eye + along * 0.33, pinch - direction, pinch, pinch + direction])
        t = np.linspace(0.15, 1, 5)[:, None]
        end = pinch + direction + axis * 0.54 * t - [0, 0.85, 0] * t**2
        tube = _tube(np.vstack((start, end)), n, radius)
        # 以最终量化的管面顶点到指腹的实际距离作保守上界，不能只量到骨骼或目标。
        verts = (tube.reshape(-1, 3) * sizes).round(3)
        distances = [
            round(float(np.linalg.norm(verts - tip * sizes, axis=1).min()) * 10, 3)
            for tip in (a, b)
        ]
        stats.update(thumbCm=distances[0], indexCm=distances[1], contact=max(distances) <= 0.18)
        patches.append(tube)
    return patches, report
