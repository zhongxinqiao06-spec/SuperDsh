"""沿实际回转母线重建放射件，保持整圈实例的身份、顺序和接触关系。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.craft_identity import _families
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _rotation
from toolkits.studio_chat.scene_radial import _euler


def seat_radial(
    spec: Record, links: list[tuple[str, str]], group: list[tuple[str, str]], step: Record
) -> Record:
    """将完整环列中的小球对齐承载环。正反两个顺序分别拟合初相，禁止拆动非完整或带后代的阵列。"""
    base = group[0][1]
    root = group[0][0].split(".radial.")[0]
    keys = [root, *(f"{root}.radial.{i}" for i in range(1, len(group)))]
    _, families = _families(spec)
    if (
        len(keys) < 4
        or set(families.get(root, [])) != set(keys)
        or set(group) != {(k, base) for k in keys}
        or any(b in keys or (a in keys and b != base) for a, b in links)
    ):
        raise ValueError("必须为同一承载件下无其他约束的整组环列")
    result = deepcopy(spec)
    objects = {o["id"]: o for o in result["objects"]}
    meshes = {m["id"]: m for m in result["meshes"]}
    if base not in objects or not set(keys) <= objects.keys():
        raise ValueError("不能拆分阵列模板")
    parent = objects[base]
    mesh = meshes[parent["mesh"]]
    members = [objects[k] for k in keys]
    sizes = np.asarray([m.get("scale", [1, 1, 1]) for m in members])
    sx, _, sz = parent.get("scale", [1, 1, 1])
    if (
        mesh["type"] != "torus"
        or abs(sx - sz) > 0.01 * sx
        or any(meshes[m["mesh"]]["type"] != "sphere" for m in members)
        or not np.allclose(sizes, sizes[0, 0], rtol=0.01)
    ):
        raise ValueError("要求圆形承载环和等尺寸球形件")
    centered = np.asarray([m["position"] for m in members]) - parent["position"]
    # 在目标环的局部平面求最近等角分布。源阵列必须有可辨认的完整周期，避免把一小段弧变成整环。
    angles = np.arange(len(keys)) * 2 * np.pi / len(keys)
    basis = np.column_stack((np.cos(angles), np.sin(angles)))
    offsets = centered - centered.mean(axis=0)
    span = np.linalg.svd(offsets, compute_uv=False)
    if span[1] < 0.5 * span[0]:
        raise ValueError("原阵列接近直线，不可扩为整环")
    harmonic = basis @ (basis.T @ offsets) * (2 / len(keys))
    if np.linalg.norm(offsets) < 1e-5 or np.linalg.norm(offsets - harmonic) > 0.25 * np.linalg.norm(
        offsets
    ):
        raise ValueError("原布局未组成一整圈")
    turn = _rotation(parent.get("rotation", [0, 0, 0]))
    local = centered @ turn
    sample = local[:, 0] + 1j * local[:, 2]
    phase, sense = max(
        ((np.sum(sample * np.exp(-1j * d * angles)), d) for d in (1, -1)),
        key=lambda pair: abs(pair[0]),
    )
    if abs(phase) < 1e-6:
        raise ValueError("环列相位不确定")
    theta = angles * sense + np.angle(phase)
    unit = np.column_stack((np.cos(theta), np.zeros_like(theta), np.sin(theta)))
    radius = sx * (0.5 + mesh.get("tube", 0.14))
    diameter = float(sizes[0, 0])
    if diameter > min(0.22 * radius, 1.85 * radius * np.sin(np.pi / len(keys))):
        raise ValueError("接合后重复件可能相交")
    # 环面外缘是正多边形。按边法线修正内接半径，保留少量嵌合，最终以真实三角面复验。
    half = np.pi / mesh.get("segments", 24)
    distance = radius * np.cos(half) / np.cos(theta % (2 * half) - half) + 0.36 * diameter
    centers = parent["position"] + (unit * distance[:, None]) @ turn.T
    for row, point in zip(members, centers, strict=True):
        row["position"] = point.tolist()
    step.update(method="radial", phase=float(np.angle(phase)), sense=sense)
    return result


def conform_rods(spec: Record, group: list[tuple[str, str]], step: Record) -> Record:
    """只处理绕同一敞口回转体、从轴心向口沿排布的完整同模细杆阵列。"""
    result = deepcopy(spec)
    objects = {o["id"]: o for o in result["objects"]}
    meshes = {m["id"]: m for m in result["meshes"]}
    ids = {a for a, _ in group}
    base = group[0][1]
    root = group[0][0].split(".radial.")[0]
    _, families = _families(spec)
    if (
        len(ids) < 3
        or not ids <= objects.keys()
        or base not in objects
        or ids != set(families.get(root, []))
        or any(b != base for _, b in group)
    ):
        raise ValueError("要求同一父件上的完整环形阵列")
    shell = objects[base]
    profile = meshes[shell["mesh"]]
    tube = meshes[objects[root]["mesh"]]
    if profile["type"] != "lathe" or tube["type"] != "tube":
        raise ValueError("缺少可核查的管道或回转母线")
    if any(o["mesh"] == tube["id"] and o["id"] not in ids for o in result["objects"]) or any(
        o["mesh"] == tube["id"] for o in result.get("arrays", [])
    ):
        raise ValueError("其他零件仍使用这条中心线")
    sx, sy, sz = shell.get("scale", [1, 1, 1])
    scales = np.asarray([objects[k].get("scale", [1, 1, 1]) for k in sorted(ids)])
    if abs(sx - sz) > 0.01 * sx or not np.allclose(scales, scales[0, 0], rtol=0.01):
        raise ValueError("轴向或径向缩放不一致")
    r, y = np.asarray(profile["profile"], dtype=float).T
    if r[0] > r[-1]:
        r, y = r[::-1], y[::-1]
    r, y = r * sx, y * sy
    radius = float(r[-1])
    if radius <= 0 or r[0] > 0.01 * radius or np.any(np.diff(r) <= 0) or np.ptp(y) > radius:
        raise ValueError("截面必须从近轴处单调展开到外缘")
    path = np.asarray(tube["path"], dtype=float) * scales[0]
    lengths = np.cumsum(np.r_[0.0, np.linalg.norm(np.diff(path, axis=0), axis=1)])
    if (
        not 0.7 * radius <= lengths[-1] <= 1.45 * radius
        or tube["radius"] * scales[0, 0] > 0.12 * radius
    ):
        raise ValueError("原件的长径比例与放射细杆不符")
    if np.linalg.norm(path[-1] - path[0]) < 0.9 * lengths[-1]:
        raise ValueError("不可覆盖弯折或环绕形状")
    center = np.asarray(shell["position"], float)
    axis = _rotation(shell.get("rotation", [0, 0, 0]))[:, 1].astype(float)
    source = objects[root]
    ends = (
        path[[0, -1]] @ _rotation(source.get("rotation", [0, 0, 0])).T + source["position"] - center
    )
    near = int(np.argmin(np.linalg.norm(ends, axis=1)))
    if np.linalg.norm(ends[near]) > 0.36 * radius or np.linalg.norm(ends[1 - near]) < 0.65 * radius:
        raise ValueError("端点位置不支持径向装配")
    # 保留原阵列的起始方位与旋转手性。仅重新参数化纵向距离，截面及采样预算不变。
    spoke = ends[1 - near]
    tangent = spoke - axis * (axis @ spoke)
    if np.linalg.norm(tangent) < 0.12 * radius:
        raise ValueError("无法辨认角度零点")
    tangent /= np.linalg.norm(tangent)
    normal = np.cross(axis, tangent)
    next_rod = objects[f"{root}.radial.1"] if f"{root}.radial.1" in ids else None
    if next_rod is None:
        raise ValueError("缺少连续的旋转序号")
    other = (
        path[-1 if near == 0 else 0] @ _rotation(next_rod.get("rotation", [0, 0, 0])).T
        + next_rod["position"]
        - center
    )
    direction = -1 if other @ normal < 0 else 1
    distance = lengths / lengths[-1] * radius
    if near:
        distance = radius - distance
    tube["path"] = (
        np.column_stack((distance, np.interp(distance, r, y), np.zeros_like(distance))) / scales[0]
    ).tolist()
    for i in range(len(ids)):
        key = f"{root}.radial.{i}" if i else root
        if key not in ids:
            raise ValueError("旋转序号不连续")
        angle = direction * 2 * np.pi * i / len(ids)
        ray = np.cos(angle) * tangent + np.sin(angle) * normal
        obj = objects[key]
        obj["position"] = center.tolist()
        obj["rotation"] = _euler(np.column_stack((ray, axis, np.cross(ray, axis))))
    step.update(method="meridian", axis=axis.tolist(), radius=radius, rods=len(ids))
    return result
