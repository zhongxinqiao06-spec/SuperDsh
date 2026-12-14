"""同轴连续放样的接缝。在已选细分密度下对接两组截面，保留零件身份。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.craft_shell import _defects
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _build, _Loft


def _join(a: Record, b: Record, delta: np.ndarray) -> bool:
    """只处理两端明确闭合的单一延续关系。相交角过大或多分叉不能直接删除端盖。"""
    left = np.array(a["sections"], float)
    right = np.array(b["sections"], float)
    if (
        a["segments"] != b["segments"]
        or not (a.get("roundStart") or left[0, 3] == 0)
        or not (b.get("roundEnd") or right[-1, 3] == 0)
        or min(*left[-1, 3:], *right[0, 3:]) <= 0
    ):
        return False
    scale = left[-1, 3:] / right[0, 3:]
    if np.max(np.maximum(scale, 1 / scale)) > 1.65:
        return False
    incoming = left[-1, :3] - left[-2, :3]
    outgoing = right[1, :3] - right[0, :3]
    size_a, size_b = np.linalg.norm(incoming), np.linalg.norm(outgoing)
    if min(size_a, size_b) < 1e-6 or incoming @ outgoing < 0.65 * size_a * size_b:
        return False
    tangent = incoming / size_a + outgoing / size_b
    tangent /= np.linalg.norm(tangent)
    center = (left[-1, :3] + right[0, :3] + delta) / 2
    left[-1, :3], right[0, :3] = center, center - delta
    left[-2, :3] = center - size_a * tangent
    right[1, :3] = center + size_b * tangent - delta
    # 共同的内圈以几何平均保持对称，近邻半径向接点缓收，以免出现颈部尖峰。
    radius = np.sqrt(left[-1, 3:] * right[0, 3:])
    left[-1, 3:] = right[0, 3:] = radius
    for row in (left[-2], right[1]):
        row[3:] = np.clip(row[3:], 0.94 * radius, 1.06 * radius)
    a.update(sections=left.tolist(), roundEnd=False, caps=False)
    b.update(sections=right.tolist(), roundStart=False, caps=False)
    # 放样末圈轴含沿曲线平行移动与扭转。直接读取实际环带首点，避免用屏幕轴重置。
    source = _Loft.model_validate(a)
    vertices, normals = _build(source)
    count = source.segments
    end = np.roll(vertices[-count:, 1], 1, axis=0)
    b["axis"] = ((end[0] - center) / radius[0]).tolist()
    target = _Loft.model_validate(b)
    begin, directions = _build(target)
    if np.max(np.linalg.norm(end - begin[:count, 0] - delta, axis=1)) > 1e-4 * min(radius):
        return False
    facing = np.roll(normals[-count:, 1], 1, axis=0) * directions[:count, 0]
    return bool(
        np.min(facing.sum(axis=1)) > 0.92 and _defects(source)[0] == 0 and _defects(target)[0] == 0
    )


def stitch_spines(spec: Record) -> None:
    """只在唯一的相接端部尝试拼合。共享网格、阵列、交叉支路和无证据的近邻保持原貌。"""
    meshes = {m["id"]: m for m in spec["meshes"]}
    referenced = [o["mesh"] for o in [*spec["objects"], *spec.get("arrays", [])]]
    ends = []
    for obj in spec["objects"]:
        mesh = meshes[obj["mesh"]]
        if (
            mesh["type"] != "loft"
            or len(mesh["sections"]) < 4
            or referenced.count(obj["mesh"]) != 1
            or any(obj.get("rotation", []))
            or obj.get("scale", [1, 1, 1]) != [1, 1, 1]
        ):
            continue
        pos = np.array(obj["position"])
        for i in (0, -1):
            ends.append((mesh, i, pos, pos + mesh["sections"][i][:3]))
    for left, side, origin, end in ends:
        if side != -1 or not left.get("caps", True):
            continue
        candidates = [r for r in ends if r[0] is not left and np.linalg.norm(r[3] - end) < 2e-6]
        if len(candidates) != 1:
            continue
        right, start, position, _ = candidates[0]
        if start != 0 or not right.get("caps", True):
            continue
        a, b = deepcopy(left), deepcopy(right)
        try:
            if _join(a, b, position - origin):
                left.update(a)
                right.update(b)
        except ValueError:
            continue
