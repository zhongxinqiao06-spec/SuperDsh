"""为合适的遮挡壳体生成开放承重框架。所有尺寸以原网格的局部坐标计算。"""

from copy import deepcopy
from math import cos, hypot, pi, sin, sqrt

import numpy as np

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import prepare_rest

type Point = tuple[float, float, float]


def _beam(
    vertices: list[list[float]], faces: list[list[int]], a: Point, b: Point, r: float
) -> None:
    x, y, z = (b[i] - a[i] for i in range(3))
    length = hypot(x, y, z)
    if length < 1e-7:
        return
    side = hypot(x, z)
    u = (-z / side, 0.0, x / side) if side > 1e-8 else (1.0, 0.0, 0.0)
    v = (y * u[2] / length, (z * u[0] - x * u[2]) / length, -y * u[0] / length)
    start = len(vertices)
    for end in (a, b):
        for s, t in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            vertices.append([round(end[i] + r * (s * u[i] + t * v[i]), 7) for i in range(3)])
    for i, j, k, last in (
        (0, 3, 2, 1),
        (4, 5, 6, 7),
        (0, 1, 5, 4),
        (1, 2, 6, 5),
        (2, 3, 7, 6),
        (3, 0, 4, 7),
    ):
        faces.extend([[start + i, start + j, start + k], [start + i, start + k, start + last]])


def _frame(mesh: Record, ribs: int, budget: int) -> Record:
    box = mesh["type"] == "box"
    raw = mesh.get("profile", [[0.5, -0.5], [0.5, 0.5]])
    if len(raw) >= 3 and (raw[0][0] == 0) != (raw[-1][0] == 0):
        ordered = np.asarray(raw if raw[0][0] == 0 else raw[::-1])
        dr, dy = np.diff(ordered, axis=0).T
        if np.all(dr > 0) and (np.all(dy >= 0) or np.all(dy <= 0)):
            # 从极点单调扩展至口沿的内凹曲面，不能当作遮挡罩拆空。
            slope = np.abs(dy / dr)
            if slope[-1] > slope[0] and np.all(np.diff(slope) >= -1e-5):
                raise ValueError("保留单口连续凹面，不能以通透框架替换")
    base, top = min(p[1] for p in raw), max(p[1] for p in raw)
    radius = max(p[0] for p in raw)
    span = top - base
    if min(span, radius) < 1e-4:
        raise ValueError("壳体高度或半径不足")
    active = [p for p in raw if p[0] > 0]
    if len(active) < 2:
        raise ValueError("截面不足以建立框架")
    # 顶底保留原轮廓上的最大非零半径；同高截面取外沿，避免把内壁也生成一套骨架。
    rings: dict[float, float] = {}
    for rad, y in active:
        rings[y] = max(rings.get(y, 0.0), rad)
    if len(rings) < 2:
        raise ValueError("壳体没有轴向高度")
    r = min(radius * 0.034, span * 0.034)
    # 仅在原截面收至极点时补小端圈，使支撑面仍精确接触原来上下两端。
    rings.setdefault(base, 3 * r)
    rings.setdefault(top, 3 * r)
    heights = sorted(rings)
    # 先尝试原轮廓和足量环向细分，预算不足时逐步减少中箍、截面和竖筋。
    for n in range(ribs, 3, -1):
        if box and n % 4:
            continue
        profile = [(rings[y], y) for y in heights]
        if len(profile) == 2:
            profile.insert(
                1, ((profile[0][0] + profile[1][0]) / 2, (profile[0][1] + profile[1][1]) / 2)
            )
        hoop = n if box else n * max(1, 24 // n)
        count = min(2048 // 8, budget // 12)
        if (len(profile) - 1) * n + 2 * hoop > count:
            hoop = n
        capacity = (count - 2 * hoop) // n + 1
        if capacity < 2:
            continue
        if len(profile) > capacity:
            profile = [profile[round(i)] for i in np.linspace(0, len(profile) - 1, capacity)]
        levels = {0, len(profile) - 1}
        if len(profile) > 2 and (len(profile) - 1) * n + 3 * hoop <= count:
            levels.add(len(profile) // 2)
        break
    else:
        raise ValueError("开放框架超过可用面数预算")

    def point(layer: int, index: int, total: int) -> Point:
        rad, y = profile[layer]
        a = index * 2 * pi / total + (pi / 4 if box else 0)
        x, z = cos(a), sin(a)
        distance = max(rad - r * sqrt(2), rad * 0.45)
        if box:
            distance /= max(abs(x), abs(z))
        return x * distance, min(top - r, max(base + r, y)), z * distance

    vertices: list[list[float]] = []
    faces: list[list[int]] = []
    for level in sorted(levels):
        for i in range(hoop):
            _beam(vertices, faces, point(level, i, hoop), point(level, i + 1, hoop), r)
    for level in range(len(profile) - 1):
        for i in range(n):
            _beam(vertices, faces, point(level, i, n), point(level + 1, i, n), r * 0.68)
    return {"id": mesh["id"], "type": "mesh", "vertices": vertices, "faces": faces}


def open_frame(spec: Record, key: str, ribs: int = 10) -> Record:
    """将显式独立实例的旋转或方形外壳改为实体梁柱，保留其材质、变换和其他实例。"""
    if type(ribs) is not int or not 4 <= ribs <= 32:
        raise ValueError("竖筋数需为4至32的整数")
    scene, geometry = prepare_rest(spec)
    result = deepcopy(spec)
    item = next((o for o in result.get("objects", []) if o["id"] == key), None)
    if item is None:
        raise ValueError("仅可替换原有显式单件，不拆分阵列")
    for obj in scene.objects:
        base, marker, suffix = obj.id.rpartition(".radial.")
        if (
            marker
            and suffix.isdecimal()
            and key in (base, obj.id)
            and any(other.id == base and other.mesh == obj.mesh for other in scene.objects)
        ):
            raise ValueError("不能拆改环形阵列")
        parts = obj.id.rsplit(".", 2)
        target = key.rsplit(".", 2)
        if (
            obj.id != key
            and obj.mesh == item["mesh"]
            and len(parts) == len(target) == 3
            and parts[0] == target[0]
            and all(p.isdecimal() for p in parts[1:] + target[1:])
        ):
            raise ValueError("不能拆改已展开的阵列")
    meshes = result["meshes"]
    index = next(i for i, m in enumerate(meshes) if m["id"] == item["mesh"])
    mesh = meshes[index]
    if mesh["type"] not in ("lathe", "cylinder", "box"):
        raise ValueError("该网格不支持框架化")
    owner = next(i for i, o in enumerate(scene.objects) if o.id == key)
    budget = 18500 - int(np.count_nonzero(geometry.owner != owner))
    frame = _frame(mesh, ribs, budget)
    if any(o.id != key and o.mesh == item["mesh"] for o in scene.objects):
        names = {m["id"] for m in meshes}
        fresh = next(f"cage.{i}" for i in range(len(names) + 1) if f"cage.{i}" not in names)
        frame["id"] = item["mesh"] = fresh
        meshes.append(frame)
    else:
        meshes[index] = frame
    if len(prepare_rest(result)[1].triangles) > 18500:
        raise ValueError("开放框架超出主体面数预算")
    return result
