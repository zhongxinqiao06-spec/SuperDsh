"""在标准骨架的静止空间裁剪服装。骨骼绑定和接缝共用顶点，举臂后不会把袖口留在原地。"""

import numpy as np
from numpy.typing import NDArray

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.humanmake_design import HumanDesign

type Points = NDArray[np.float64]
type Faces = NDArray[np.int32]


def _smooth(points: Points, faces: Faces, weight: Points, count: int) -> Points:
    # 在绑定前对衣料作一环扩散，所有材料共用位移。手指和五官的权重严格为零。
    edges = faces[:, [0, 1, 2, 0]]
    a, b = edges[:, :-1].ravel(), edges[:, 1:].ravel()
    degree = np.bincount(a, minlength=len(points)).clip(1)
    p = points
    for _ in range(count):
        mean = np.column_stack(
            [np.bincount(a, weights=v[b], minlength=len(p)) / degree for v in p.T]
        )
        p = p + weight[:, None] * (mean - p)
    return p


def _normal(p: Points, faces: Faces) -> Points:
    tri = p[faces]
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    result = np.zeros_like(p)
    for ids in faces.T:
        np.add.at(result, ids, normals)
    return result / np.maximum(np.linalg.norm(result, axis=1, keepdims=True), 1e-10)


def dress(rig: Record, design: HumanDesign) -> tuple[Points, dict[str, Faces]]:
    """衣物包络、袖口与鞋底随人体蒙皮。只输出完整的着装曲面及其着色分组。"""
    p = rig["vertices"].astype(float)
    x, y, z = p.T.copy()
    faces = rig["faces"]
    owner = rig["names"][rig["ids"][np.arange(len(p)), rig["weights"].argmax(axis=1)]]
    arm = np.char.find(owner, "arm") >= 0
    hand = (
        np.char.startswith(owner, "finger")
        | np.char.startswith(owner, "metacarpal")
        | np.char.startswith(owner, "wrist")
    )
    shoes = y < (-6.60 if design.outfit == "jacket" else -7.03)
    neck = 6.02
    cloth = (y < neck) & ~hand
    body = (y > 0.55) & (y < 5.58) & ~arm & ~hand & (abs(x) < 1.94)
    # 将衣襟从皮肤细节独立出来，用腰、胸与肩的不同松量形成布料垂坠。
    loose = {"sport": 0.105, "jacket": 0.19, "knit": 0.13}[design.outfit]
    drape = np.interp(
        y, [0.55, 0.9, 1.45, 2.7, 3.7, 4.7, 5.58], [0, 0.58, 0.72, 0.88, 0.98, 0.56, 0]
    )
    front = np.interp(y, [0.5, 1.5, 2.6, 3.93, 4.7, 5.6], [1.21, 1.38, 1.37, 1.42, 1.26, 0.83])
    depth = np.sqrt(np.maximum(0.0, 1 - (x / 1.86) ** 2))
    p[:, 2] += np.where(body & (z > 0.32), (front * depth - z) * drape, 0.0)
    p[:, 0] *= 1 + np.where(body, 0.14 * drape * np.exp(-(((y - 2.25) / 1.2) ** 2)), 0)
    # 靴筒入口沿小腿内收。隐藏在鞋内的足面不占渲染预算。
    strength = np.where(cloth, 0.34, 0.0)
    p = _smooth(p, faces, strength, 3)
    inflate = np.where(y < 0.75, 0.10, loose)
    inflate = np.where(shoes, 0.125, inflate)
    inflate = np.where(arm, loose * 0.7, inflate)
    inflate = np.where(cloth, inflate, 0.0)
    p += inflate[:, None] * _normal(p, faces)
    p = _smooth(p, faces, strength, 2)
    t = np.clip((-y - 6.12) / 1.0, 0, 1)
    p[:, 0] += (np.sign(x) * 2.18 - p[:, 0]) * t * 0.32
    p[:, 2] *= 1 - 0.39 * t
    return p, {"surface": rig["lod"]}


def _split(tri: Points, field: int, level: float) -> tuple[Points, Points]:
    """按静止空间标量切开三角面，在蒙皮位置用相同重心坐标插值，边界两侧严格共点。"""
    below = tri[:, :, field] < level
    counts = below.sum(axis=1)
    sides = [[tri[counts == 3]], [tri[counts == 0]]]
    for side, n in enumerate((1, 2)):
        keep = counts == n
        if not np.any(keep):
            continue
        src = tri[keep]
        unique = (below[keep] if n == 1 else ~below[keep]).argmax(axis=1)
        i = np.arange(len(src))
        a, b, c = [src[i, (unique + offset) % 3] for offset in range(3)]

        def hit(x: Points, a: Points = a) -> Points:
            t = ((level - a[:, field]) / (x[:, field] - a[:, field]))[:, None]
            return a + (x - a) * t

        u, v = hit(b), hit(c)
        sides[side].append(np.stack((a, u, v), axis=1))
        sides[1 - side].extend([np.stack((u, b, c), axis=1), np.stack((u, c, v), axis=1)])
    return np.concatenate(sides[0]), np.concatenate(sides[1])


def tailor(rest: Points, body: Points, faces: Faces, design: HumanDesign) -> dict[str, Points]:
    """衣襟、下摆、袖口与领口按连续裁片切割，避免面数较少时锯齿状的材质边界。"""
    x, y, z = rest.T
    wrist = (abs(x) - 4.31) * 0.52 - (y - 2.45) * 0.46 + (z - 1.76) * 0.72
    # 只在手臂这一侧取腕横断面，在颈根取领口，躯干和下摆独立。
    seam = np.where(abs(x) > 3.2, wrist + 0.08, y - 5.90 - 0.12 * abs(x))
    data = np.column_stack((body, x, y, z, seam))[faces]
    data = data[data[:, :, 4].mean(axis=1) > -7.12]
    hem = {"jacket": 1.02, "sport": 1.04, "knit": 0.9}[design.outfit]
    pants, upper = _split(data, 4, hem)
    trim, upper = _split(upper, 4, hem + (0.32 if design.outfit == "jacket" else 0.2))
    cloth, skin = _split(upper, 6, 0)
    coat, band = _split(cloth, 6, -0.21)
    u, h, w = skin[:, :, 3:6].mean(axis=1).T
    lips = (h > 6.485) & (h < 6.68) & (abs(u) < 0.235) & (w > 1.46)
    pieces = {
        "skin": skin[~lips],
        "lips": skin[lips],
        "pants": pants,
        "cuffs": np.concatenate((trim, band)),
    }
    if design.outfit != "knit":
        front = coat[:, :, 5].mean(axis=1) > 0.4
        width = 0.062 if design.outfit == "jacket" else 0.032
        panel = coat[front].copy()
        if design.outfit == "jacket":
            # 两片翻领在胸前会合，下段接拉链。插值切线随同一组胸椎蒙皮。
            panel[:, :, 3] /= 1 + np.clip(panel[:, :, 4] - 4.45, 0, 1.2) * 6
        right, rest_coat = _split(panel, 3, -width)
        zipline, left = _split(rest_coat, 3, width)
        pieces["edge"] = zipline
        coat = np.concatenate((coat[~front], right, left))
    pieces["coat"] = coat
    return {k: v[:, :, :3] for k, v in pieces.items() if len(v)}
