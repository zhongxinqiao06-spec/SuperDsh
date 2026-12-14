"""用静止裁片建立褶皱坐标，按摆姿后的一环压缩和屈曲角度驱动真实顶点。"""

import numpy as np

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.humanmake_design import HumanDesign
from toolkits.studio_chat.humanmake_garment import Points, _normal


def folds(rig: Record, clothed: Points, posed: Points, design: HumanDesign) -> Points:
    """仅作用于衣料区。用骨段弧长沿袖管和裤管排布弯折，避开腕、鞋口和颈根。"""
    faces = rig["lod"]
    rest = rig["vertices"].astype(float)
    x, y, z = rest.T
    normals = _normal(posed, faces)
    src, dst = faces.ravel(), faces[:, [1, 2, 0]].ravel()

    def lengths(p: Points) -> Points:
        return np.linalg.norm(p[src] - p[dst], axis=1)

    shrink = np.clip(1 - lengths(posed) / np.maximum(lengths(clothed), 1e-8), 0, 0.55)
    compression = np.bincount(src, weights=shrink, minlength=len(rest)) / np.maximum(
        np.bincount(src, minlength=len(rest)), 1
    )

    # 连续斜褶，折峰比折谷窄；内弯缩短时增高，拉伸侧保持平整。
    def wave(t: Points) -> Points:
        return np.cos(t) + 0.22 * np.cos(2 * t)

    style = {"sport": 0.78, "knit": 0.9, "jacket": 1.0}[design.outfit]
    waist = np.exp(-(((y - 1.8) / 0.89) ** 2)) * np.clip((2.15 - abs(x)) * 3, 0, 1)
    delta = waist * (
        0.046 + wave(8.1 * y + 1.65 * x + 0.6 * z) * (0.040 + 0.045 * abs(design.pose.bend) / 90)
    )
    bones = dict(zip(rig["names"], rig["bone_heads"], strict=True))
    for suffix, side, sign in [(".L", design.pose.left, 1), (".R", design.pose.right, -1)]:
        for joint, proximal, distal, bend in (
            ("lowerarm01", "upperarm01", "wrist", side.elbow),
            ("lowerleg01", "upperleg01", "foot", side.knee),
        ):
            pivot = bones[joint + suffix]
            axis = bones[distal + suffix] - bones[proximal + suffix]
            axis = axis / np.linalg.norm(axis)
            v = rest - pivot
            t = v @ axis
            radial = v - t[:, None] * axis
            radius = np.linalg.norm(radial, axis=1)
            arm = distal == "wrist"
            # 肘部与膝部沿经线形成不同密度的折痕，裤脚另受鞋口挤压。
            mask = np.clip((1.43 - radius) * 3, 0, 1) * (x * sign > 0)
            if arm:
                mask *= np.clip((abs(x) - 1.95) * 4, 0, 1) * np.clip((1.78 - t) * 3, 0, 1)
            else:
                mask *= np.clip(-y + 0.32, 0, 1) * np.clip(y + 6.72, 0, 1)
            phase = (10.3 if arm else 7.7) * t + sign * radial[:, 0] * 2.4 + radial[:, 2]
            depth = 0.043 + 0.048 * bend / 155 + 0.085 * compression
            width = 1.0 if arm else 1.35
            shape = (0.055 if arm else 0.084) + depth * wave(phase) * np.exp(-((t / width) ** 2))
            if not arm:
                shape += 0.058 * wave(phase - 1.3) * np.exp(-(((t - 2.4) / 0.56) ** 2))
            delta += mask * shape
    return posed + normals * (style * np.clip(delta, -0.07, 0.21))[:, None]
