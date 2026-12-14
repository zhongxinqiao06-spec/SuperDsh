"""以装配件的真实表面重心拟合共轴等分结构。只在静态工程中补齐用户要求的方向。"""

from collections.abc import Sequence
from math import atan2, degrees, hypot
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from pydantic import Field

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest

type _Vector = NDArray[np.float64]


class Ring(Contract):
    """一个零件行在每个方位各有一件，首行决定整体方位。轴可用世界轴或枢轴局部轴。"""

    center: str
    axis: Literal["x", "y", "z", "localX", "localY", "localZ"]
    count: int = Field(ge=3, le=32)
    rows: list[list[str]] = Field(min_length=1, max_length=10)


def dimensions(spec: Record) -> dict[str, tuple[_Vector, _Vector]]:
    """返回实际表面形心和包围盒跨度，弯曲网格的局部原点不一定在零件中心。"""
    scene, mesh = prepare_rest(spec)
    table = {}
    for i, obj in enumerate(scene.objects):
        faces = mesh.triangles[mesh.owner == i].astype(np.float64)
        cross = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
        weights = np.linalg.norm(cross, axis=1)
        if weights.sum() < 1e-12:
            raise ValueError("退化零件不可用于空间推理")
        center = np.average(faces.mean(axis=1), weights=weights, axis=0)
        table[obj.id] = (center, np.ptp(faces.reshape(-1, 3), axis=0))
    return table


def _euler(matrix: _Vector) -> list[float]:
    h = hypot(matrix[0, 0], matrix[1, 0])
    y = atan2(-matrix[2, 0], h)
    x = atan2(matrix[2, 1], matrix[2, 2]) if h > 1e-6 else atan2(-matrix[1, 2], matrix[1, 1])
    z = atan2(matrix[1, 0], matrix[0, 0]) if h > 1e-6 else 0
    return [degrees(x), degrees(y), degrees(z)]


def _directions(angles: Sequence[float], step: float) -> Record:
    sorted_angles = np.sort(np.asarray(angles) % 360)
    gaps = np.diff(np.append(sorted_angles, sorted_angles[0] + 360))
    # 只按空间方向计数，同一方向的叠片不能冒充多个有效分支。
    count = max(1, int(np.sum(gaps > 0.35 * step)))
    return {
        "angles": sorted_angles.round(2).tolist(),
        "distinct": count,
        "maxStepError": round(float(np.max(np.abs(gaps - step))), 2),
    }


def _plane(points: _Vector) -> _Vector | None:
    """由至少三个非共线形心测量重复件的分布平面，拒绝近直线和非共面分布。"""
    if len(points) < 3:
        return None
    _, spread, axes = np.linalg.svd(points - points.mean(axis=0), full_matrices=False)
    if spread[1] < max(1e-5, 0.3 * spread[0]) or spread[2] > 0.08 * spread[1]:
        return None
    return axes


def array_evidence(table: dict[str, tuple[_Vector, _Vector]]) -> list[Record]:
    """独立复测编译器的环形复制件。局部扫掠可形成开弧，不能由间隔自动断言缺件。"""
    groups: dict[str, list[str]] = {}
    for key in table:
        root, sep, index = key.rpartition(".radial.")
        if sep and root in table and index.isdecimal():
            groups.setdefault(root, [root]).append(key)
    evidence = []
    for root, keys in groups.items():
        coords = np.asarray([table[k][0] for k in keys])
        axes = _plane(coords)
        item: Record = {"base": root, "instances": len(keys)}
        evidence.append(item)
        if axes is None:
            item["unresolved"] = "点数不足、重叠、近共线或非平面"
            continue
        center = coords.mean(axis=0)
        xy = (coords - center) @ axes[:2].T
        design = np.column_stack((xy * 2, np.ones(len(xy))))
        offset = np.linalg.lstsq(design, np.sum(xy**2, axis=1), rcond=None)[0][:2]
        xy -= offset
        radii = np.linalg.norm(xy, axis=1)
        if float(np.ptp(radii)) > 0.2 * float(radii.mean()):
            item["unresolved"] = "拟合中心不稳定"
            continue
        measured = _directions(
            np.rad2deg(np.arctan2(xy[:, 1], xy[:, 0])).tolist(), 360.0 / len(keys)
        )
        item.update(
            center=(center + offset @ axes[:2]).round(5).tolist(),
            normal=axes[2].round(5).tolist(),
            **measured,
        )
    return evidence


def _aligned(frame: _Vector, points: _Vector) -> _Vector:
    # 模型可能把局部轴当成世界轴。只接受平面中心与枢轴接近且平面法向明显不同的证据。
    axes = _plane(points)
    if axes is None:
        return frame
    length = float(np.linalg.norm((points - points.mean(axis=0)), axis=1).mean())
    normal = axes[-1]
    if np.linalg.norm(points.mean(axis=0) @ axes[:2].T) > length * 0.25:
        return frame
    if abs(normal @ frame[:, 2]) > 0.94:
        return frame
    if normal[np.argmax(np.abs(normal))] < 0:
        normal = -normal
    axis = frame[:, np.argmin(np.abs(frame[:, :2].T @ normal))]
    axis = axis - normal * (axis @ normal)
    axis /= np.linalg.norm(axis)
    return np.column_stack((axis, np.cross(normal, axis), normal))


class RadialFit:
    """按同一实测轴心，对照声明数量与角度，保持已有零件和共享网格标识。"""

    def __init__(self, spec: Record, ring: Ring) -> None:
        if spec.get("motions"):
            raise ValueError("已绑定运动的零件不能重排")
        self.spec, self.ring = spec, ring
        self.parts = {o["id"]: o for o in spec["objects"]}
        table = dimensions(spec)
        if ring.center not in self.parts:
            raise ValueError("枢轴不存在")
        self.origin = table[ring.center][0]
        self.step = 360.0 / ring.count
        basis = np.eye(3)
        if ring.axis.startswith("local"):
            basis = _rotation(self.parts[ring.center].get("rotation", [0, 0, 0])).astype(float)
        index = "xyz".index(ring.axis[-1].lower())
        self.frame = np.roll(basis, -(index + 1), axis=1)
        self.declared = self.frame[:, 2].copy()
        self.rows: list[list[str]] = []
        self.angles: dict[str, float] = {}
        for group in ring.rows:
            if not group or len(group) > ring.count or len(set(group)) != len(group):
                raise ValueError("同类行数量不符合等分约束")
            names = list(group)
            for key in group:
                base = key.split(".radial.")[0]
                if key not in self.parts:
                    raise ValueError("引用了缺失的实例")
                names.extend(
                    k for k in self.parts if k not in names and k.split(".radial.")[0] == base
                )
            if len(names) > ring.count:
                raise ValueError("行内实例超出等分数量，禁止自动删件")
            if not self.rows:
                self.frame = _aligned(
                    self.frame, np.asarray([table[k][0] - self.origin for k in names])
                )
            for key in names:
                if key == ring.center or key in self.angles:
                    raise ValueError("枢轴与各行成员必须各自独立")
                delta = (table[key][0] - self.origin) @ self.frame
                if hypot(*delta[:2]) < max(1e-5, np.linalg.norm(table[key][1]) * 0.03):
                    raise ValueError("无法从穿轴零件确定唯一方位")
                self.angles[key] = degrees(atan2(delta[1], delta[0])) % 360
            # 同一扇区内的两条不同边缘分别随动，不把左右边缘误配到对向扇区。
            if self.rows and len(names) == 2 and not any(".radial." in k for k in names):
                first = self.angles[self.rows[0][0]]
                offsets = [(self.angles[k] - first) % 360 / self.step for k in names]
                a, b = [round(v) % ring.count for v in offsets]
                diff = abs((offsets[0] - offsets[1] + ring.count / 2) % ring.count - ring.count / 2)
                if a == b and diff > 0.25:
                    self.rows.extend([[k] for k in names])
                    continue
            self.rows.append(names)

    def measure(self) -> Record:
        """逐行统计空间扇区，不采用模型自报数量。"""
        stats = [_directions([self.angles[k] for k in row], self.step) for row in self.rows]
        valid = all(
            r["distinct"] == self.ring.count and r["maxStepError"] < self.step * 0.15 for r in stats
        )
        return {
            "rows": self.rows,
            "count": self.ring.count,
            "pivot": self.origin.round(6).tolist(),
            "normal": self.frame[:, 2].round(6).tolist(),
            "declaredNormal": self.declared.round(6).tolist(),
            "stats": stats,
            "regular": valid,
        }

    def _slots(self, row: list[str], offset: float) -> list[tuple[str, str, float]]:
        # 先保留最接近现有位置的扇区，再把重叠件分配给空位；只为真正缺失的方位新增副本。
        choices = []
        for i, key in enumerate(row):
            for j in range(self.ring.count):
                delta = (self.angles[row[0]] + self.step * j - self.angles[key] + 180) % 360 - 180
                choices.append((abs(delta), i, j, delta))
        used: set[int] = set()
        slots: dict[int, tuple[str, str, float]] = {}
        for _, i, j, delta in sorted(choices):
            if i not in used and j not in slots:
                slots[j] = (row[i], row[i], delta + offset)
                used.add(i)
        for j in range(self.ring.count):
            if j not in slots:
                base = row[0].split(".radial.")[0]
                slots[j] = (row[0], f"{base}.radial.{self.ring.count + j}", j * self.step + offset)
        return [slots[j] for j in range(self.ring.count)]

    def candidate(self, half_step: bool) -> tuple[Record, Ring, float]:
        """围绕同一世界空间枢轴平移并旋转局部坐标系，必要时缩小到构图原有下界。"""
        offset = self.step * 0.5 if half_step else 0.0
        edits: dict[str, Record] = {}
        rows = []
        for row in self.rows:
            slots = self._slots(row, offset)
            rows.append([key for _, key, _ in slots])
            for source, key, angle in slots:
                if key in edits or (key != source and key in self.parts):
                    raise ValueError("复制件标识冲突")
                part = self.parts[source]
                c, s = np.cos(np.radians(angle)), np.sin(np.radians(angle))
                rot = self.frame @ np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]]) @ self.frame.T
                center = self.origin + rot @ (np.asarray(part["position"]) - self.origin)
                pose = rot @ _rotation(part.get("rotation", [0, 0, 0]))
                edits[key] = {
                    **part,
                    "id": key,
                    "position": center.tolist(),
                    "rotation": _euler(pose),
                }
        result = {**self.spec, "objects": list((self.parts | edits).values())}
        scene, mesh = prepare_rest(result)
        if len(mesh.triangles) > 18500 or len(scene.objects) > 160:
            raise ValueError("重复装配超过运动主体预算")
        floor = float(prepare_rest(self.spec)[1].triangles[:, :, 1].min())
        low = float(mesh.triangles[:, :, 1].min())
        scale = 1.0
        if low < floor - 1e-4 and self.origin[1] > floor:
            scale = float((self.origin[1] - floor) / (self.origin[1] - low))
            if scale < 0.3:
                raise ValueError("补齐方向后主体超出承载高度")
            for obj in edits.values():
                obj["position"] = (
                    self.origin + (np.asarray(obj["position"]) - self.origin) * scale
                ).tolist()
                obj["scale"] = (np.asarray(obj.get("scale", [1.0, 1.0, 1.0])) * scale).tolist()
        return result, self.ring.model_copy(update={"rows": rows}), scale
