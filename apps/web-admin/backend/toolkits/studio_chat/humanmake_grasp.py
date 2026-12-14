"""由掌骨比例解拇指对掌、食指弯曲和其余手指的放松弧度，无需预置动作。"""

from functools import lru_cache
from math import acos, cos, sin

import numpy as np
from numpy.typing import NDArray

type Points = NDArray[np.float64]


def _unit(v: Points) -> Points:
    length = float(np.linalg.norm(v))
    if length < 1e-8:
        raise ValueError("捏合需要完整、非退化的手掌与指骨")
    return v / length


def _rotate(axis: Points, angle: float) -> Points:
    x, y, z = axis
    cross = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + sin(angle) * cross + (1 - cos(angle)) * (cross @ cross)


def _curl(links: Points, point: Points, arch: Points, pinch: float) -> list[Points]:
    # 固定中节、远节协同屈曲率，按指尖到掌指关节的长度反解弯曲总量。
    lengths = np.linalg.norm(links, axis=1)
    along = _unit(point)
    tangent = _unit(arch - (along @ arch) * along)
    lo, hi = 0.0, 1.55
    phase = np.array([0.0, 1.0, 1.70])
    for _ in range(20):
        mid = (lo + hi) / 2
        if abs(lengths @ np.exp(1j * phase * mid)) > np.linalg.norm(point):
            lo = mid
        else:
            hi = mid
    angles = phase * mid
    angles = np.angle(lengths @ np.exp(1j * angles)) - angles
    result = []
    for link, angle in zip(links, angles, strict=True):
        axis = _unit(link)
        direction = along * cos(angle) + tangent * sin(angle)
        diff = np.cross(axis, direction)
        rotation = acos(float(np.clip(axis @ direction, -1, 1)))
        result.append(_rotate(_unit(diff), rotation * pinch) if rotation > 1e-7 else np.eye(3))
    return result


@lru_cache(maxsize=64)
def _fingers(raw: bytes, pinch: float, left: bool) -> tuple[Points, ...]:
    # 每次求解的数百次 FK 复用相同指骨局部姿势，不缓存整套人物的顶点或权重。
    joints = np.frombuffer(raw, dtype=np.float64).reshape(-1, 3)
    bones = joints[1:].reshape(5, 4, 3)
    down = _unit(bones[2, 0] - joints[0])
    radial = _unit(bones[1, 0] - bones[4, 0])
    inward = _unit(np.cross(down, radial)) * (1 if left else -1)
    radial = _unit(np.cross(inward, down)) * (1 if left else -1)
    links = np.diff(bones, axis=1)
    lengths = np.linalg.norm(links, axis=2).sum(axis=1)
    # 两个可达球相交，选交圆面向掌心的一点。留出指腹厚度和夹持缝隙。
    a, b = bones[:2, 0]
    gap = 0.145 * min(lengths[:2])
    span = b - a - down * gap
    dist = float(np.linalg.norm(span))
    axis = _unit(span)
    u, v = lengths[0] * 0.93, lengths[1] * 0.79
    height = (dist * dist + u * u - v * v) / (2 * dist)
    toward = inward + 0.15 * radial
    tip = (
        a
        + height * axis
        + np.sqrt(max(0.0, u * u - height * height)) * _unit(toward - (axis @ toward) * axis)
    )
    theta = 1 if left else -1
    rotations = _curl(links[0], tip - a, radial, pinch)
    rotations += _curl(links[1], tip + gap * down - b, down + 0.30 * radial, pinch)
    for digit in range(2, 5):
        for k in range(3):
            # 越靠尺侧越放松内扣，捏合时逐节收起；近节弧度始终最小。
            angle = (0.045 + 0.015 * digit + pinch * (0.14 + 0.05 * digit)) * (1.0, 2.55, 3.25)[k]
            rotations.append(_rotate(radial, -theta * angle))
    return tuple(rotations)


def finger_frames(
    heads: dict[str, Points], tails: dict[str, Points], suffix: str, pinch: float, wrist: Points
) -> dict[str, Points]:
    """生成相对于腕骨的十五节指骨朝向。拇指和食指对掌时保留全部骨长。"""
    names = [f"finger{i}-{j}{suffix}" for i in range(1, 6) for j in range(1, 4)]
    joints = [heads["wrist" + suffix]]
    for i, name in enumerate(names):
        joints.append(heads[name])
        if i % 3 == 2:
            joints.append(tails[name])
    rotations = _fingers(np.asarray(joints, float).tobytes(), pinch, suffix == ".L")
    return {k: wrist @ r for k, r in zip(names, rotations, strict=True)}


def fingertips(
    frames: dict[str, Points],
    tails: dict[str, Points],
    suffix: str,
    vertices: Points,
    dominant: NDArray[np.str_],
) -> tuple[Points, Points, Points]:
    """在拇指、食指末节的最终可见顶点上寻找最近对，避免把骨轴距离误报为表面接触。"""
    surfaces = []
    for digit in (1, 2):
        name = f"finger{digit}-3{suffix}"
        frame = frames[name]
        tip = frame[:3, :3] @ tails[name] + frame[:3, 3]
        points = vertices[dominant == name]
        surfaces.append(points[np.argsort(np.linalg.norm(points - tip, axis=1))[:64]])
    a, b = surfaces
    if not len(a) or not len(b):
        raise ValueError("人体网格缺少可见的末节指腹顶点")
    distances = np.linalg.norm(a[:, None, :] - b[None, :, :], axis=2)
    i, j = np.unravel_index(distances.argmin(), distances.shape)
    return (a[i] + b[j]) / 2, a[i], b[j]
