"""双足静态支持域、粗分段质心和肢体间隙。用于低成本 IK 候选筛选，不替代网格自交检测。"""

import numpy as np
from numpy.typing import NDArray

type _Array = NDArray[np.float64]

_ANGLE = np.arange(16) * np.pi / 8
_DIRECTIONS = np.column_stack((np.sin(_ANGLE), np.cos(_ANGLE)))
_SOLE = np.array(
    [[0.0, -0.85, -0.55], [0.0, -0.82, 1.38], [0.0, -0.769, 1.85], [0.0, -0.742, 1.94]]
)


def _dist(point: _Array, a: _Array, b: _Array) -> float:
    axis = b - a
    t = min(1.0, max(0.0, float((point - a) @ axis) / max(1e-8, float(axis @ axis))))
    return float(np.linalg.norm(point - a - t * axis))


def support(
    frames: dict[str, _Array], heads: dict[str, _Array], residual: list[float]
) -> dict[str, float]:
    """约束脚底落差、足底支撑投影、膝间隙、腕肘与小腿间隙，返回实测厘米数。"""

    def at(k: str) -> _Array:
        f = frames[k]
        return f[:3, :3] @ heads[k] + f[:3, 3]

    # 体段集中质量近似。头颈 8%、躯干骨盆 50%，双侧大腿/小腿脚/手臂共 42%。
    com = 0.08 * at("head") + 0.19 * at("spine05") + 0.16 * at("spine03") + 0.15 * at("spine02")
    knees, ankles, ground, areas, arms = [], [], [], [], []
    slopes, clearance_torso = [], []
    waist, neck = at("spine03"), at("neck01")
    for s in (".L", ".R"):
        hip, knee, ankle = (at(k + s) for k in ("upperleg01", "lowerleg01", "foot"))
        shoulder, elbow, wrist = (at(k + s) for k in ("upperarm01", "lowerarm01", "wrist"))
        knees.append(knee)
        ankles.append(ankle)
        arms.append((shoulder, elbow, wrist))
        com += (
            0.05 * hip
            + 0.08 * knee
            + 0.03 * ankle
            + 0.015 * shoulder
            + 0.02 * elbow
            + 0.015 * wrist
        )
        frame = frames["foot" + s][:3, :3]
        # 掌骨承重点与脚跟，抬起的部分随离地高度逐步退出支撑域。
        patch = ankle + _SOLE @ frame.T
        h = float(patch[:, 1].min())
        ground.append(h)
        base = patch[patch[:, 1].argmin()]
        patch = base + (patch - base) * np.exp(-6 * (patch[:, 1:2] - h))
        areas.append(patch[:, [0, 2]])
        slopes.append(abs(float(frame[1, 2])))
        residual.extend([max(0.0, 0.85 - float(frame[1, 1])) * 2.5, 0.45 * float(frame[1, 2])])
        # 股骨前摆必须给腹胸部留出厚度，不允许靠穿过躯干来缩短抓取距离。
        for t, radius in ((0.50, 1.76), (0.75, 1.96), (1.0, 1.90)):
            margin = _dist(hip + t * (knee - hip), waist, neck) - radius
            clearance_torso.append(margin)
            residual.append(max(0.0, -margin))
    residual.append(1.20 * min(slopes))
    # 长距离前后分腿会把支撑脚推至脚尖。按本人腿长为静态抓取保留膝部屈伸空间。
    stride = abs(float(ankles[0][2] - ankles[1][2]))
    length = float(np.linalg.norm(hip - knee) + np.linalg.norm(knee - ankle))
    residual.append(0.22 * max(0.0, stride - 0.72 * length))
    gap = ground[0] - ground[1]
    # 以 16 条平面法线评估支撑多边形上的越界距离，扣除鞋尖、脚跟接触斑半宽。
    projections = (com[[0, 2]] - np.concatenate(areas)) @ _DIRECTIONS.T
    excess = np.maximum(0.0, projections.min(axis=0) - 0.25)
    residual.extend(1.25 * excess)
    residual.append(2.0 * gap)
    knee_gap = float(knees[0][0] - knees[1][0])
    foot_gap = float(ankles[0][0] - ankles[1][0])
    residual.extend([max(0.0, 1.37 - knee_gap), max(0.0, 1.24 - foot_gap)])
    clearance = []
    for shoulder, elbow, wrist in arms:
        for knee, ankle in zip(knees, ankles, strict=True):
            # 用关节和两骨中点快速排除前臂穿膝、腕穿小腿及上臂穿过大腿顶端。
            for point, radius in ((elbow, 1.02), ((elbow + wrist) / 2, 0.95), (wrist, 0.83)):
                distance = _dist(point, knee, ankle) - radius
                clearance.append(distance)
                residual.append(max(0.0, -distance))
            residual.append(max(0.0, 1.18 - _dist(knee, shoulder, elbow)))
    return dict(
        soleGapCm=10 * abs(gap),
        strideCm=stride * 10,
        supportOverflowCm=10 * float(excess.max()),
        kneeSeparationCm=10 * knee_gap,
        ankleSeparationCm=10 * foot_gap,
        armShinMarginCm=10 * min(clearance),
        torsoThighMarginCm=10 * min(clearance_torso),
        supportTiltDeg=float(np.degrees(np.arcsin(min(1.0, min(slopes))))),
    )
