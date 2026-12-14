"""根据相交或同轴关系复审旋转件。几何存储统一以局部 Y 为旋转轴。"""

from copy import deepcopy
from math import atan2, degrees, hypot

import numpy as np

from toolkits.studio_chat.craft_inspection import guard_form, inspect_form, side_view
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest

_INSTRUCTION = """
只核验给定旋转件的轴向，结合题意、正面与斜侧实拍，排除制作时正侧方向混淆。返回{reason:可见证据,axes:[{id:可修件ID,axis:[nx,ny,nz]}]}。axis是单位法向量，不是欧拉角，未错位的不用列出。世界X朝右，Y朝上，Z指向观众。水平环应绕[0,1,0]，正立环绕[0,0,1]，侧立环绕[1,0,0]。箍带通常与被套件同轴。注意是否本应交错的多层环意外成了共面同心圈。倾斜的碗面与边缘圈应同轴，保持凹凸朝向。不要猜测改动，无法确定时axes留空。
"""


def orient(spec: Record, changes: Record) -> tuple[Record, list[str]]:
    """将实测方向和目标轴对照。仅调整独立旋转体，保留原位置、缩放、配色。"""
    mesh = {m["id"]: m["type"] for m in spec["meshes"]}
    result = deepcopy(spec)
    objects = {o["id"]: o for o in result["objects"]}
    axes = changes.get("axes")
    if not isinstance(axes, list) or len(axes) > 24:
        raise ValueError("轴向表过长或缺失")
    edited: list[str] = []
    seen = set()
    for row in axes:
        if (
            not isinstance(row, dict)
            or set(row) != {"id", "axis"}
            or not isinstance(row.get("id"), str)
        ):
            raise ValueError("轴向建议需要零件和方向")
        k = row["id"]
        if (
            k not in objects
            or k in seen
            or ".radial." in k
            or any(name.startswith(k + ".radial.") for name in objects)
        ):
            raise ValueError("零件未知、已重复或属于阵列")
        seen.add(k)
        item = objects[k]
        kind = mesh[item["mesh"]]
        if kind not in {"torus", "lathe", "cylinder", "cone"}:
            raise ValueError("只允许旋转体")
        axis = np.asarray(row["axis"])
        if (
            axis.shape != (3,)
            or axis.dtype.kind not in "fiu"
            or not 0.8 <= np.linalg.norm(axis) <= 1.2
        ):
            raise ValueError("方向必须为单位向量")
        axis = axis / np.linalg.norm(axis)
        old = _rotation(item.get("rotation", [0.0, 0.0, 0.0]))[:, 1]
        dot = float(axis @ old)
        if kind in {"cylinder", "torus"} and dot < 0:
            axis = -axis
            dot = -dot
        if dot >= 0.98:
            continue
        x, y, z = axis
        item["rotation"] = [degrees(atan2(z, hypot(x, y))), 0.0, degrees(atan2(-x, y))]
        edited.append(k)
    return result, edited


def seat_rims(spec: Record, plan: Record) -> tuple[Record, list[str]]:
    """半径吻合且明确要求接触的敞口旋转体与边圈共面。保护无关装饰环。"""
    result = deepcopy(spec)
    meshes = {m["id"]: m for m in result["meshes"]}
    items = {o["id"]: o for o in result["objects"]}
    changes = []
    for link in plan.get("members", []):
        if (
            link.get("joint") != "touch"
            or link["id"] not in items
            or link.get("parent") not in items
        ):
            continue
        shell, ring = items[link["id"]], items[link["parent"]]
        # 设计树只决定受力关系，不能假设圈永远是父件。共面约束对接触的两端对称。
        if meshes[shell["mesh"]]["type"] == "torus" and meshes[ring["mesh"]]["type"] == "lathe":
            ring, shell = shell, ring
        if meshes[shell["mesh"]]["type"] != "lathe" or meshes[ring["mesh"]]["type"] != "torus":
            continue
        if any(
            k.split(".radial.")[0] in (shell["id"], ring["id"]) and ".radial." in k for k in items
        ):
            continue
        profile = np.array(meshes[shell["mesh"]]["profile"])
        end = int(np.argmax(profile[:, 0]))
        if end not in (0, len(profile) - 1) or min(profile[0, 0], profile[-1, 0]) > 1e-5:
            continue
        scale = np.array(shell.get("scale", [1, 1, 1]))
        radius = profile[end, 0] * scale[0]
        across = np.array(ring.get("scale", [1, 1, 1]))[[0, 2]] * 0.5
        # 口沿应落在环管覆盖的径向区间内。管径随网格与实例缩放变化，
        # 固定比例会漏掉粗圈，也会错误接受细圈旁的空隙。
        tube = float(meshes[ring["mesh"]].get("tube", 0.14))
        half_width = across * 2 * tube
        if (
            radius <= 0
            or np.any(abs(across - radius) > half_width)
            or abs(scale[2] - scale[0]) > 0.02 * scale[0]
        ):
            continue
        if np.linalg.norm(np.subtract(ring["position"], shell["position"])) > 0.15 * radius:
            continue
        height = profile[end, 1] * scale[1]
        if abs(height) > radius * 0.45:
            continue
        normal = _rotation(ring.get("rotation", [0.0, 0.0, 0.0]))[:, 1]
        sight = np.subtract(spec["camera"]["eye"], ring["position"])
        if abs(sight @ normal) < 0.1 * np.linalg.norm(sight):
            continue
        # 零高度表示原点就在口沿，开口朝向仍需从口沿与剖面底点的差确定。
        opening = height - profile[-1 - end, 1] * scale[1]
        if (normal @ sight) * opening < 0:
            normal = -normal
        x, y, z = normal
        shell["rotation"] = [degrees(atan2(z, hypot(x, y))), 0.0, degrees(atan2(-x, y))]
        shell["position"] = (np.array(ring["position"]) - height * normal).tolist()
        changes.append(shell["id"])
    return result, changes


def audit_axes(task: CreativeSession, plan: Record, hero: Record) -> Record:
    """在完整装配前检查同轴误差，双视图保护失败时按原始姿态回退。"""
    if task.reference or task.budget - task.calls < 14 or not plan.get("members"):
        return hero
    types = {m["id"]: m["type"] for m in hero["meshes"]}
    available = {}
    repeat = {o["id"].split(".radial.")[0] for o in hero["objects"] if ".radial." in o["id"]}
    for item in hero["objects"]:
        k = item["id"]
        kind = types[item["mesh"]]
        if kind not in {"torus", "lathe", "cylinder", "cone"} or k in repeat or ".radial." in k:
            continue
        normal = _rotation(item.get("rotation", [0.0, 0.0, 0.0]))[:, 1]
        available[k] = [kind, np.round(item["position"], 3).tolist(), normal.round(4).tolist()]
    if len(available) < 2 or not any(v[0] in {"torus", "lathe"} for v in available.values()):
        return hero
    record: Record = {"changed": False, "editable": available}
    try:
        data = task.ask(
            "axis-intent",
            _INSTRUCTION,
            {
                "可修件[类型,中心,当前轴]": available,
                "结构": [m for m in plan["members"] if m["id"] in available],
            },
            lambda _: None,
            (
                ("正面", render_scene({**hero, "width": 480, "height": 280})),
                ("侧面", render_scene(side_view(hero))),
            ),
            attempts=1,
        )
    except InvalidCandidate:
        task.save("axis-review", {**record, "invalid": "未获得可用轴向建议"})
        return hero
    try:
        candidate, edited = orient(hero, data)
        candidate, rims = seat_rims(candidate, plan)
        record["seatedRims"] = rims
        edited = list(dict.fromkeys(edited + rims))
        record["edited"] = edited
        if edited:
            before = inspect_form(hero, plan, None, [])
            after = inspect_form(candidate, plan, None, [])
            veto = guard_form(before, after)
            for key in edited:
                changed = next(o for o in candidate["objects"] if o["id"] == key)
                normal = _rotation(changed["rotation"])[:, 1]
                axis = np.asarray(available[key][2])
                for other, (_, center, direction) in available.items():
                    offset = np.subtract(center, available[key][1])
                    norm = float(np.linalg.norm(offset))
                    if other == key or norm < 1e-4 or abs(axis @ direction) < 0.99:
                        continue
                    # 绕视轴倾斜的装配体依赖真实中心连线，不可将其全部扳正到观察坐标。
                    if abs(axis @ offset) > 0.99 * norm and abs(normal @ offset) < 0.92 * norm:
                        veto.append("轴向修订破坏已有共轴中心线")
                        break
            earlier = {r["id"]: r for r in before["front"]["objects"]}
            if any(
                r["projected"] < 0.09 * earlier[r["id"]]["projected"]
                and earlier[r["id"]]["projected"] > 100
                for r in after["front"]["objects"]
            ):
                veto.append("新方向导致较大旋转件投影严重缩小")
            if len(prepare_rest(candidate)[1].triangles) > 18500:
                veto.append("主体预算不足")
            record["blockers"] = veto
            if not veto:
                record["changed"] = True
                hero = candidate
    except (ValueError, TypeError, KeyError) as error:
        record["invalid"] = str(error)[:120]
    task.save("axis-review", record)
    return hero
