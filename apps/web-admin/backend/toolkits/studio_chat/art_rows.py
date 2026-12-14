"""曲线景深阵列。模型只定义组的首尾、尺寸和装饰语法，编译为已有场景网格与实例。"""

from math import atan2, cos, degrees, hypot, pi, sin
from random import Random
from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Camera, Material, prepare

type _Vector = Annotated[
    list[Annotated[float, Field(ge=-10000, le=10000)]], Field(min_length=3, max_length=3)
]


class Row(BaseModel):
    """端点为屏幕底边中心和正深度，实例沿世界直线排列，灭点由相机决定。"""

    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    kind: Literal["block", "column", "arcade", "crag", "rail", "slab"]
    start: _Vector
    end: _Vector
    size: _Vector
    count: int = Field(ge=1, le=48)
    material: str = Field(min_length=1, max_length=64)
    trim: str | None = Field(default=None, max_length=64)
    variation: float = Field(default=0, ge=0, le=0.95)
    yaw: float = Field(default=0, ge=-360, le=360)


class SetPlan(BaseModel):
    """共享新材质与远近成组结构。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    materials: list[Material] = Field(min_length=1, max_length=36)
    rows: list[Row] = Field(min_length=1, max_length=30)
    seed: int = Field(ge=0, le=999999)


def rows(spec: Record, plan: SetPlan) -> Record:
    """沿三维线段布置连续透视实体，统一换算装饰、边线和元件，限制展开规模。"""
    random = Random(plan.seed)
    plane = Projection(Camera.model_validate(spec["camera"]))
    parts: Record = {
        "materials": [m.model_dump(exclude_unset=True) for m in plan.materials],
        "meshes": [{"type": "box", "id": "rowBox"}],
        "objects": [],
    }
    objects = parts["objects"]
    # 结构行依附水面或主体最低承托面。剔除近景中会把主角整体挡住的横穿实例。
    _, main = prepare(spec)
    pts = main.triangles.reshape(-1, 3)
    water = spec.get("effects", {}).get("water")
    floor = water["level"] if water else float(pts[:, 1].min())
    local = (pts - plane.eye) @ plane.axes
    extent = local[:, :2] / local[:, 2:3]
    left, bottom = extent.min(axis=0)
    right, top = extent.max(axis=0)
    symbols = {m.id for m in plan.materials if m.surface and m.surface.kind == "label"}
    if not water:
        span = float(local[:, 2].max()) * 4
        origin = pts.mean(axis=0)
        foundation = next(
            (r.material for r in plan.rows if r.kind == "slab" and r.material not in symbols),
            plan.rows[0].material,
        )
        objects.append(
            {
                "id": "foundation",
                "material": foundation,
                "mesh": "rowBox",
                "position": [float(origin[0]), floor - span / 2, float(origin[2])],
                "scale": [span, span, span],
            }
        )
    for row in plan.rows:
        start, end = plane.world(row.start), plane.world(row.end)
        w, h, d = [a * row.start[2] / plane.focal for a in row.size]
        if min(w, h, d) <= 0:
            raise ValueError("尺寸必须全为正数")
        if row.count > 1 and start == end:
            raise ValueError("多件阵列的首尾不能重合")
        mat, trim = row.material, row.trim or row.material
        if trim in symbols:
            trim = mat
        previous_visible = False
        for i in range(row.count):
            t = i / max(1, row.count - 1)
            x, y, z = [a + (b - a) * t for a, b in zip(start, end, strict=True)]
            size = h * (1 + random.uniform(-row.variation, row.variation))
            # 所有成组构筑物从基面生长，独立悬浮装饰由画板层添加。
            y = floor
            if row.kind == "arcade":
                size = h
            centerline = (np.array([x, y + size * 0.5, z]) - plane.eye) @ plane.axes
            pu, pv, pd = centerline
            if pd <= 0 or (
                pd - d / 2 < local[:, 2].max()
                and pu + w / 2 > left * pd
                and pu - w / 2 < right * pd
                and pv + size * 0.55 > bottom * pd
                and pv - size * 0.55 < top * pd
            ):
                previous_visible = False
                continue
            angle = row.yaw

            def put(
                width: float,
                height: float,
                depth: float,
                offset: float,
                color: str,
                dx: float = 0,
                dz: float = 0,
                tilt: float = 0,
                mesh: str = "rowBox",
                center: tuple[float, float, float] = (x, y, z),
                yaw: float = angle,
            ) -> None:
                if len(objects) >= 480:
                    raise ValueError("组合展开超过480件，请减少各组数量")
                a = yaw * pi / 180
                px, py, pz = center
                objects.append(
                    {
                        "id": f"row{len(objects)}",
                        "mesh": mesh,
                        "material": color,
                        "scale": [round(v, 5) for v in (width, height, depth)],
                        "position": [
                            round(px + cos(a) * dx + sin(a) * dz, 5),
                            round(py + offset, 5),
                            round(pz + cos(a) * dz - sin(a) * dx, 5),
                        ],
                        "rotation": [0, yaw, tilt],
                    }
                )

            if row.kind == "block":
                put(w, size, d, size * 0.5, mat)
                put(w * 1.03, size * 0.038, d * 1.03, size * 0.91, trim)
                put(w * 0.72, size * 0.09, d * 0.72, size * 1.045, mat)
                put(w * 1.06, size * 0.065, d * 1.06, size * 0.09, trim)
                if row.trim:
                    put(w * 0.035, size, d * 0.99, size * 0.5, trim, -w * 0.5)
            elif row.kind == "crag":
                a = random.uniform(-1, 1)
                put(w, size, d, size * 0.47, mat, tilt=7 * a)
                put(
                    w * 0.84,
                    size * 0.68,
                    d * 0.92,
                    size * 0.28,
                    trim,
                    w * 0.25 * a,
                    d * 0.23,
                    -9 * a,
                )
                put(w * 0.87, size * 0.27, d * 1.18, size * 0.12, mat, -w * 0.1, d * 0.08, 5 * a)
            elif row.kind in {"arcade", "column"}:
                if not any(m["id"] == "rowRound" for m in parts["meshes"]):
                    parts["meshes"].append({"type": "cylinder", "id": "rowRound", "segments": 12})
                put(w, size, d, size * 0.5, mat, mesh="rowRound")
                for pos in (0.06, 0.94):
                    put(w * 1.38, size * 0.12, d * 1.38, size * pos, trim)
                if previous_visible and row.kind == "arcade":
                    # 局部拱券由十二个切向楔段组成，按两柱间实际跨度旋转。

                    vx, vz = (
                        (end[0] - start[0]) / (row.count - 1),
                        (end[2] - start[2]) / (row.count - 1),
                    )
                    radius = hypot(vx, vz) * 0.5
                    for part in range(12):
                        rad = (part + 0.5) * pi / 12
                        put(
                            radius * 0.3,
                            w * 0.85,
                            d,
                            size + sin(rad) * radius,
                            mat if part % 2 else trim,
                            dx=radius * (cos(rad) - 1),
                            tilt=degrees(rad) + 90,
                            yaw=degrees(atan2(-vz, vx)),
                        )
            elif row.kind == "rail":
                put(w, size, d, size * 0.5, mat)
                put(w * 1.04, size * 0.085, d * 1.04, size, trim)
            else:
                put(w, size, d, size * 0.5, mat)
            previous_visible = True
    return parts
