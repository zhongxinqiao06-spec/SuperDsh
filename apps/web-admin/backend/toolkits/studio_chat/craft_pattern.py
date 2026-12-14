"""处理装配体中不合法的重复件。模型只补充重复规律，保留已有造型及其他物件。"""

from copy import deepcopy
from typing import Literal

import numpy as np
from pydantic import Field

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import _rotation


class Orbit(Contract):
    """以画板坐标中的枢轴为中心，在物件所在的世界空间旋转。"""

    axis: Literal["x", "y", "z"]
    center: list[float] = Field(min_length=3, max_length=3)
    count: int = Field(ge=2, le=32)
    sweep: float = Field(gt=0, le=360, default=360)


def repeat_radial(component: Record, orbit: Orbit, pivot: list[float]) -> Record:
    """保留网格引用，围绕单轴旋转世界坐标中的实例位置与局部方向。"""
    base = component["objects"][0]
    axis = "xyz".index(orbit.axis)
    indices = [(axis + 1) % 3, (axis + 2) % 3]
    rotation = base.get("rotation", [0.0, 0.0, 0.0])
    pre_rotated = any(rotation[i] for i in indices)
    origin = np.asarray(pivot, dtype=np.float64)
    offset = np.asarray(base["position"]) - origin
    objects = []
    for i in range(orbit.count):
        degrees = i * orbit.sweep / orbit.count
        a = np.deg2rad(degrees)
        rel = offset.copy()
        rel[indices] = (
            np.asarray([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]]) @ offset[indices]
        )
        angles = list(rotation)
        angles[axis] += degrees
        if pre_rotated and i:
            # 先应用局部旋转，再绕世界轴转动。俯仰接近直角时固定末轴，保留其余复合角。
            axis_angles = [0.0, 0.0, 0.0]
            axis_angles[axis] = degrees
            matrix = _rotation(axis_angles) @ _rotation(rotation)
            h = np.hypot(matrix[0, 0], matrix[1, 0])
            y = np.arctan2(-matrix[2, 0], h)
            if h > 1e-6:
                x = np.arctan2(matrix[2, 1], matrix[2, 2])
                z = np.arctan2(matrix[1, 0], matrix[0, 0])
            else:
                x = np.arctan2(-matrix[1, 2], matrix[1, 1])
                z = 0.0
            angles = np.rad2deg([x, y, z]).tolist()
        objects.append(
            {
                **base,
                "position": (origin + rel).tolist(),
                "rotation": angles,
                "id": base["id"] if i == 0 else f"{base['id']}.radial.{i}",
            }
        )
    return {**component, "objects": objects}


def recover_pattern(task: CreativeSession, raw: Record) -> Record:
    """只对缺少排布规律或零步长的阵列补问，保持已知数量，不能用重叠实例凑数。"""
    broken = [
        item
        for item in raw.get("pieces", [])
        if isinstance(item, dict)
        and item.get("step") in (None, [0, 0, 0])
        and "count" in item
        and "orbit" not in item
    ]
    if not broken:
        raise ValueError("未发现可恢复的阵列")

    def fix(data: Record) -> Record:
        result = deepcopy(raw)
        if set(data) != {p["id"] for p in broken}:
            raise ValueError("请逐个补充指定零件的重复规律")
        for piece in result["pieces"]:
            if piece["id"] not in data:
                continue
            replacement = data[piece["id"]]
            if isinstance(replacement, list):
                if (
                    len(replacement) != 3
                    or not all(type(x) in (int, float) for x in replacement)
                    or not any(replacement)
                ):
                    raise ValueError("直线增量需要三个数且不全为零")
                piece["step"] = replacement
            else:
                pattern = Orbit.model_validate(replacement)
                if pattern.count != piece["count"]:
                    raise ValueError("不能改变原阵列数量")
                piece.pop("step", None)
                piece.pop("count")
                piece["orbit"] = pattern.model_dump()
        return result

    def validate(data: Record) -> None:
        fix(data)

    data = task.ask(
        "pattern",
        "重复件的分布规律缺失或间距全零，确定其真实分布。保持原数量。只返回以待修复ID为键的对象。值是直线间隔[dx,dy,dz]像素，或环形分布{center:[轴心x,y,z],axis:'x'或'y'或'z',count:2~32,sweep:360}。画板1200×700，y向下，z朝向观看者。",
        {"待修复": broken, "装配": raw["pieces"]},
        validate,
    )
    return fix(data)
