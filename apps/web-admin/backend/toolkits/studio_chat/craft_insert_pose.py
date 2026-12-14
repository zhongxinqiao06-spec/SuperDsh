"""插入姿态的实测与刚体约束。所有测量均从本次交付网格重算，不以目标数值代替观测。

方向对齐与矩阵正交化参照 libigl 的旋转分类和极分解（MPL-2.0）。
https://github.com/libigl/libigl/blob/main/include/igl/rotation_matrix_from_directions.cpp
https://github.com/libigl/libigl/blob/main/include/igl/polar_svd.cpp
这里用无向主轴的同半球选择、Rodrigues 矩阵和 NumPy 的 SVD 独立计算，不引入外部代码。
"""

from dataclasses import dataclass
from math import cos, radians, sin

import numpy as np

from toolkits.studio_chat.craft_insert import Insertion, axis_tilt
from toolkits.studio_chat.craft_section_probe import probe_shape
from toolkits.studio_chat.craft_shell_clearance import Cavity, Coordinates
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _rotation
from toolkits.studio_chat.scene_radial import _euler


def full_height(shell: Cavity) -> float:
    """总外高含底厚，不能用内腔深度代替。返回局部高度。"""
    return float((shell.stats["depth"] + shell.stats["bottomThickness"]) / shell.world[1, 1])


def entry_center(body: Coordinates, level: float) -> Coordinates | None:
    """裁剪所有穿过入口平面的三角形边。求截面横向包络中心，保留共面顶点。"""
    points = body.reshape(-1, 3)
    adjacent = np.roll(body, 1, axis=1).reshape(-1, 3)
    ya, yb = points[:, 1], adjacent[:, 1]
    crossed = ((ya < level) & (yb > level)) | ((ya > level) & (yb < level))
    fraction = (level - ya[crossed]) / (yb[crossed] - ya[crossed])
    hits = points[crossed] + fraction[:, None] * (adjacent[crossed] - points[crossed])
    cut = np.vstack((points[ya == level], hits))[:, (0, 2)]
    if not len(cut):
        return None
    return (cut.min(axis=0) + cut.max(axis=0)) / 2


def _axis(shell: Cavity, body: Coordinates) -> list[float] | None:
    # 复用面积二阶矩主轴。投回世界方向，避免把容器自身的非均匀缩放和偏心误作插入件倾角。
    try:
        measured = probe_shape(body @ shell.world, [0, 1, 0], "long", [], "none")["axis"][
            "measured"
        ]
    except ValueError:
        return None
    return list(measured) if measured is not None else None


def measure_pose(shell: Cavity, body: Coordinates, pose: Insertion, values: Record) -> list[str]:
    """复核用户明确选择的姿态，未声明的自由度只受真实内腔约束。"""
    issues: list[str] = []
    key = values["id"]
    lip = shell.heights[-1]
    height = full_height(shell)
    depth = float(lip - body[:, :, 1].min())
    observed: Record = {"depth": depth / height}
    values.update(intent=pose.model_dump(), observed=observed)
    if (
        depth < pose.depth[0] * height - shell.tolerance
        or depth > pose.depth[1] * height + shell.tolerance
    ):
        issues.append(f"{key} 插入深度占外高 {observed['depth']:.6g}，要求 {pose.depth}")
    offset = entry_center(body, lip)
    if offset is not None:
        observed["offset"] = (offset / shell.radius[-1]).tolist()
    if pose.offset is not None:
        requested = np.asarray(pose.offset) * shell.radius[-1]
        if offset is None or np.max(abs(offset - requested)) > shell.tolerance:
            issues.append(f"{key} 入口偏移实测 {observed.get('offset')}，要求 {pose.offset}")
    if pose.tilt is not None:
        axis = _axis(shell, body)
        if axis is None:
            issues.append(f"{key} 缺少唯一的实物长轴，无法证明插入倾角")
        else:
            angle = axis_tilt(axis)
            observed.update(axis=axis, tilt=angle)
            # 世界坐标以 float32 量化，容许精确边界上的角度舍入。
            if not pose.tilt[0] - 1e-4 <= angle <= pose.tilt[1] + 1e-4:
                issues.append(f"{key} 插入倾角实测 {angle:.6g}°，要求 {pose.tilt}°")
    return issues


@dataclass(frozen=True, eq=False)
class Move:
    """同一插入子装配共享一个世界刚体变换，包含显式角度修正时同步旋转阵列步长。"""

    delta: Coordinates
    turn: Coordinates | None = None
    pivot: Coordinates | None = None

    def apply(self, item: Record) -> None:
        """一次写入对象位置、方向及可选阵列步长。"""
        pos = np.asarray(item["position"])
        if self.turn is not None and self.pivot is not None:
            pos = self.pivot + self.turn @ (pos - self.pivot)
            # 现有旋转矩阵为 float32。直接对近万向锁矩阵反解欧拉角会放大量化误差。
            # 投影到最近正交矩阵后再反解，保持刚体，不放宽验收误差。
            matrix = self.turn @ _rotation(item.get("rotation", [0, 0, 0]))
            left, _, right = np.linalg.svd(matrix)
            item["rotation"] = _euler(left @ right)
            for key in ("step", "rowStep"):
                if key in item:
                    item[key] = (self.turn @ np.asarray(item[key])).tolist()
        item["position"] = (pos + self.delta).tolist()


def tilt_correction(
    shell: Cavity,
    body: Coordinates,
    tilt: list[float],
    design_axis: list[float] | None,
) -> tuple[Coordinates, Coordinates] | None:
    """仅修正明确的倾角误差。优先用冻结长轴，否则保留实物方位。竖直且缺失方位时不猜方向。"""
    measured = _axis(shell, body)
    if measured is None:
        return None
    angle = axis_tilt(measured)
    if tilt[0] - 1e-4 <= angle <= tilt[1] + 1e-4:
        return None
    current = np.asarray(measured)
    if design_axis is not None:
        if not tilt[0] - 1e-8 <= axis_tilt(design_axis) <= tilt[1] + 1e-8:
            return None
        desired = np.asarray(design_axis, dtype=float)
        desired /= np.linalg.norm(desired)
    else:
        radial = np.linalg.norm(current[[0, 2]])
        if radial < 1e-6 or abs(current[1]) < 1e-6:
            return None
        requested = radians(min(tilt[1], max(tilt[0], angle)))
        desired = current * (sin(requested) / radial)
        desired[1] = cos(requested)
    if current @ desired < 0:
        desired = -desired
    # 无向长轴已选择同一半球，最短旋转不会遇到相反向量的奇点。
    x, y, z = np.cross(current, desired)
    skew = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    transform = np.eye(3) + skew + skew @ skew / (1 + current @ desired)
    points = body.reshape(-1, 3) @ shell.world
    return transform, (points.min(axis=0) + points.max(axis=0)) / 2
