"""在基形头骨坐标系中构造五官，轮廓以毫米级深度差分层，转头时保持贴合。"""

import numpy as np
from numpy.typing import NDArray

from toolkits.studio_chat.humanmake_garment import Points


def _head_region(faces: NDArray[np.intp], lip_count: int, size: int) -> NDArray[np.bool_]:
    # 双手可能出现在嘴前。只沿共享顶点传播唇部所属连通分量，不依靠空间距离区分手和脸。
    labels = np.arange(size)
    a = faces.ravel()
    b = np.roll(faces, -1, axis=1).ravel()
    while True:
        previous = labels
        labels = previous.copy()
        np.minimum.at(labels, a, previous[b])
        labels = labels[labels]
        if np.array_equal(previous, labels):
            return np.isin(labels, labels[faces[-lip_count:]])


def refine_face(pieces: dict[str, Points], head: Points) -> dict[str, Points]:
    """合并旧色块，按头骨坐标柔化脸颊和额头，保留眼睑、鼻翼与下颌的转折。"""
    skin = np.concatenate((pieces["skin"], pieces["lips"]))
    points, inv = np.unique(skin.reshape(-1, 3), axis=0, return_inverse=True)
    faces = inv.reshape(-1, 3)
    local = (points - head[:3, 3]) @ head[:3, :3]
    x, y, z = local.T.copy()
    # 限制作用区，零权重区域（手、耳、颈）不经过再量化或逆变换。
    d = np.minimum.reduce((y - 6.22, 8.08 - y, z - 0.91, 0.73 - abs(x)))
    mask = (d > 0) & _head_region(faces, len(pieces["lips"]), len(points))
    eyelid = ((abs(x) - 0.315) / 0.154) ** 2 + ((y - 7.28) / 0.061) ** 2
    nose = (x / 0.202) ** 2 + ((y - 6.96) / 0.18) ** 2
    amount = np.clip(d * 6, 0, 1) * np.clip(eyelid - 0.75, 0.03, 1) * np.clip(nose, 0.14, 1)
    edge = faces[:, [0, 1, 2, 0]]
    a, b = edge[:, :-1].ravel(), edge[:, 1:].ravel()
    degree = np.bincount(a, minlength=len(points)).clip(1)
    for _ in range(3):
        mean = np.stack(
            [np.bincount(a, weights=v[b], minlength=len(points)) / degree for v in local.T], axis=1
        )
        local += (0.36 * amount[:, None]) * (mean - local)
    # 口轮匝肌区域略向后收，为上、下唇和内侧遮片留下厚度。
    local[:, 2] -= 0.034 * np.exp(-((x / 0.24) ** 4 + ((y - 6.61) / 0.105) ** 4))
    points[mask] = local[mask] @ head[:3, :3].T + head[:3, 3]
    # 分块会在块边界断开共享顶点的法线，将面部集中至同一块。
    order = np.argsort(-d[faces].mean(axis=1), kind="stable")
    return {**{k: v for k, v in pieces.items() if k != "lips"}, "skin": points[faces[order]]}


def _patch(x: Points, y: Points, z: Points) -> Points:
    pts = np.stack(np.broadcast_arrays(x, y, z), axis=-1)
    a, b, c, d = pts[:-1, :-1], pts[:-1, 1:], pts[1:, :-1], pts[1:, 1:]
    return np.stack((a, b, c, b, d, c), axis=-2).reshape(-1, 3, 3)


def _lens(
    x: float, y: float, z: float, width: float, height: float, depth: float, steps: int, n: int = 14
) -> Points:
    # 只编译朝外可见的弧面，外沿压入眼眶，不生成眼球背面的冗余几何。
    u = np.linspace(0, 2 * np.pi, n + 1)
    t = np.linspace(0.0, np.pi / 2, steps + 1)[:, None]
    lens = _patch(
        x + width * np.sin(t) * np.cos(u), y + height * np.sin(t) * np.sin(u), z + depth * np.cos(t)
    )
    return np.concatenate((lens[1 : 2 * n : 2], lens[2 * n :]))[:, ::-1]


def _lips() -> tuple[Points, Points]:
    u = np.linspace(-1.0, 1.0, 17)
    x = 0.272 * u
    bulge = np.maximum(0.0, 1 - u * u)
    crease = 6.60 + 0.023 * u * u - 0.006 * np.cos(2 * np.pi * u)
    bow = 0.06 + 0.022 * np.exp(-(((abs(u) - 0.28) / 0.18) ** 2))
    depth = 1.565 - 0.146 * u * u - 0.013 * abs(u)
    gap = 0.007 * bulge + 0.002
    y = np.stack(
        [
            crease - 0.083 * bulge - gap,
            crease - 0.043 * bulge - gap,
            crease - gap,
            crease + gap,
            crease + 0.46 * bow * bulge + gap,
            crease + bow * bulge + gap,
        ]
    )
    z = depth + np.array([-0.077, -0.007, -0.022, 0.001, 0.014, -0.038])[:, None] * bulge
    bands = _patch(x, y, z).reshape(len(y) - 1, -1, 3, 3)
    return np.concatenate(bands[[0, 1, 3, 4]]), bands[2]


def features() -> dict[str, list[Points]]:
    """由同一眼球曲率派生虹膜、瞳孔和高光，眉弓和眼线沿面部截线绘制。"""
    lips, crease = _lips()
    result = {"eyes": [], "hair": [], "iris": [], "pupil": [crease], "lips": [lips]}
    for side in (-1.0, 1.0):
        center = 0.31 * side
        result["eyes"].append(_lens(center, 7.282, 1.247, 0.174, 0.153, 0.154, 4, 16))
        result["iris"].append(_lens(center, 7.286, 1.389, 0.056, 0.059, 0.020, 2))
        result["pupil"].append(_lens(center, 7.287, 1.406, 0.032, 0.033, 0.008, 2, 12))
        result["eyes"].append(_lens(center - 0.016, 7.302, 1.414, 0.014, 0.014, 0.005, 1, 8))
        u = np.linspace(0.0, 1.0, 11)
        thickness = np.sin(np.pi * u) ** 0.5
        x = 0.118 + 0.39 * u
        y = 7.452 + 0.046 * np.sin(np.pi * u) - 0.021 * u**4
        z = np.interp(
            x, [0.12, 0.20, 0.30, 0.40, 0.45, 0.51], [1.505, 1.477, 1.439, 1.385, 1.35, 1.296]
        )
        brow = _patch(
            side * x,
            y + np.array([-0.018, 0, 0.024])[:, None] * thickness,
            z + np.array([-0.009, 0.017, -0.003])[:, None],
        )
        result["hair"].append(brow[:, :: int(side)])
        y = 7.269 + 0.028 * u + 0.037 * np.sin(u * np.pi)
        x = 0.179 + 0.274 * u
        z = np.interp(
            x,
            [0.179, 0.22, 0.26, 0.30, 0.35, 0.4, 0.45],
            [1.401, 1.402, 1.407, 1.411, 1.407, 1.396, 1.358],
        )
        lash = _patch(x * side, y + np.array([-0.006, 0.009])[:, None] * thickness, z)
        result["pupil"].append(lash[:, :: int(side)])
    return result
