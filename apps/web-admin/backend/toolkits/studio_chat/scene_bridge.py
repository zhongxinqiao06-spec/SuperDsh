"""只延长有间隙的放样端点。固定实例、远端和所有半径，在真实网格上复核。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import _Array, _closest, _shell
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest


def _terminals(mesh: Record, faces: _Array) -> tuple[_Array, _Array]:
    """按 sweep 的面带顺序选取端盖、极点或无盖的开口边，排除靠近中段的侧面。"""
    loft = mesh["type"] == "loft"
    n = mesh.get("segments", 16 if loft else 12)
    first = loft and (mesh.get("roundStart", False) or mesh["sections"][0][3] == 0)
    last = loft and (mesh.get("roundEnd", False) or mesh["sections"][-1][3] == 0)
    caps = mesh.get("caps", True)
    # 面带先下三角，再上三角，随后为首尾端盖。尖端交错少一组面。
    cap_count = (int(not first) + int(not last)) * n if caps else 0
    body = len(faces) - cap_count
    upper = (body + (int(last) - int(first)) * n) // 2
    if first:
        start = np.repeat(faces[upper : upper + 1, :1], 3, axis=1)
    elif caps:
        start = faces[body : body + n]
    else:
        start = faces[:n][:, [0, 1, 0]]
    if last:
        end = np.repeat(faces[upper - 1 : upper, 2:], 3, axis=1)
    elif caps:
        end = faces[-n:]
    else:
        end = faces[body - n : body][:, [1, 2, 1]]
    return start, end


def _editable(spec: Record, child: str, parent: str) -> Record:
    objects = {item["id"]: item for item in spec.get("objects", [])}
    if child == parent or child not in objects or parent not in objects:
        raise ValueError("接合需要两个不同的独立物件")
    if any(child in (e["left"], e["right"]) for e in spec.get("seams", [])) or any(
        child == port["id"] for fork in spec.get("forks", []) for port in fork["ports"]
    ):
        raise ValueError("不能单独延长已共享接缝的部件，请共同修订相邻放样")
    for key, instance in objects.items():
        base, marker, suffix = key.rpartition(".radial.")
        if (
            marker
            and suffix.isdecimal()
            and base in objects
            and objects[base]["mesh"] == instance["mesh"]
            and {base, key} & {child, parent}
        ):
            raise ValueError("不能拆改环形阵列")
    item = objects[child]
    mesh = next(m for m in spec["meshes"] if m["id"] == item["mesh"])
    if mesh["type"] not in {"tube", "loft"}:
        raise ValueError("接合只适用于管道或放样曲线")
    if any(o["mesh"] == item["mesh"] and o["id"] != child for o in spec["objects"]) or any(
        o["mesh"] == item["mesh"] for o in spec.get("arrays", [])
    ):
        existing = {m["id"] for m in spec["meshes"]}
        if len(existing) >= 48:
            raise ValueError("拆分共享曲线超出网格预算")
        key = next(f"bridge.{i}" for i in range(49) if f"bridge.{i}" not in existing)
        mesh = {**deepcopy(mesh), "id": key}
        spec["meshes"].append(mesh)
        item["mesh"] = key
    return mesh


def bridge_end(spec: Record, child: str, parent: str) -> Record:
    """在副本中延长真实最近端，固定远端控制点。非端部最近或超出安全尺度时拒绝。"""
    if not isinstance(child, str) or not isinstance(parent, str):
        raise ValueError("接合需要物件 ID")
    scene, geometry = prepare_rest(spec)
    result = deepcopy(spec)
    mesh = _editable(result, child, parent)
    ids = {item.id: i for i, item in enumerate(scene.objects)}
    index = ids[child]
    item = scene.objects[index]
    transform = np.diag(item.scale) @ _rotation(item.rotation).T
    points = mesh["path"] if mesh["type"] == "tube" else mesh["sections"]
    xyz = np.asarray(points, dtype=np.float64)[:, :3] @ transform
    support = _shell(geometry.triangles[geometry.owner == ids[parent]].astype(np.float64))
    faces = geometry.triangles[geometry.owner == index].astype(np.float64)
    body = _shell(faces)
    if np.linalg.norm(xyz[-1] - xyz[0]) <= 0.05 * body.size:
        raise ValueError("闭环或端部重叠，不能单独伸长")
    gap = float(np.linalg.norm(_closest(body, support, 4096)))
    tolerance = max(1e-6, 1e-5 * min(support.size, body.size))
    if gap <= tolerance or gap > 0.85 * body.size:
        raise ValueError("曲线已连接或间隙过大")
    vectors = [_closest(_shell(end), support, 4096) for end in _terminals(mesh, faces)]
    side = int(np.argmin(np.linalg.norm(vectors, axis=1)))
    delta = vectors[side]
    distance = float(np.linalg.norm(delta))
    if distance - gap > max(tolerance, 0.01 * body.size):
        raise ValueError("最近点位于中段，不能伸长端点")
    target = 0 if side == 0 else -1
    direction = xyz[target] - xyz[1 if side == 0 else -2]
    if delta @ direction <= distance * np.linalg.norm(direction) * 0.08:
        raise ValueError("接合方向偏离端部，伸长将折叠曲线")
    tip = np.asarray(points[target][:3], dtype=np.float64)
    total = np.zeros(3)
    # 延伸后截面标架可能转动，重新测量端部而非直接假设平移成功。
    for _ in range(4):
        total += delta * (1 + min(0.05, 0.001 * min(body.size, support.size) / distance))
        if np.linalg.norm(total) > 0.86 * body.size or total @ direction <= 0:
            raise ValueError("接合超出曲线可延展范围")
        points[target] = [
            *(tip + np.linalg.solve(transform.T, total)).tolist(),
            *points[target][3:],
        ]
        _, revised = prepare_rest(result)
        faces = revised.triangles[revised.owner == index].astype(np.float64)
        delta = _closest(_shell(_terminals(mesh, faces)[side]), support, 4096)
        distance = float(np.linalg.norm(delta))
        if (
            distance <= tolerance
            and np.linalg.norm(_closest(_shell(faces), support, 4096)) <= tolerance
        ):
            return result
        if distance <= tolerance:
            break
    raise ValueError("端点接合复查未通过")
