"""把透视画板上的轮廓和设计尺寸反投影成三维网格。第二机位和水面反射使用同一份实体。"""

from math import radians, tan
from typing import Annotated, Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Camera, Material, unit
from toolkits.studio_chat.scene_raster import basis

type _Number = Annotated[float, Field(ge=-10000, le=10000)]
type _Triple = Annotated[list[_Number], Field(min_length=3, max_length=3)]
type _Point = Annotated[list[_Number], Field(min_length=3, max_length=5)]
type _Name = Annotated[str, Field(pattern=r"^[\w.-]{1,60}$")]


class Piece(BaseModel):
    """at 是画板坐标及正向镜头深度。曲线各点独立定深度，半径和尺寸以画板像素表达。"""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    id: _Name
    material: _Name
    kind: Literal["box", "sphere", "cone", "cylinder", "torus", "loft", "tube"]
    at: _Triple | None = None
    size: _Triple | None = None
    rotation: _Triple | None = None
    points: list[_Point] | None = Field(default=None, min_length=2, max_length=48)
    radius: float | None = Field(default=None, gt=0, le=10000)
    segments: int | None = Field(default=None, ge=6, le=48)
    steps: int | None = Field(default=None, ge=1, le=12)
    twist: float | None = Field(default=None, ge=-3600, le=3600)
    roundStart: bool = False
    roundEnd: bool = False
    count: int = Field(default=1, ge=1, le=256)
    step: _Triple | None = None

    @model_validator(mode="after")
    def validate_fields(self) -> Self:
        if self.kind != "loft" and (self.twist is not None or self.roundStart or self.roundEnd):
            raise ValueError("圆钝端与扭转只适用于loft")
        if self.kind in ("loft", "tube"):
            if not self.points or self.at or self.rotation or self.size:
                raise ValueError("曲线只写绝对 points，不可另写 at/size/rotation")
            if any(len(p) != (5 if self.kind == "loft" else 3) for p in self.points):
                raise ValueError("loft 每个点 5 个数字，tube 每个点 3 个数字")
        elif self.points or not self.at or not self.size or min(self.size) <= 0 or self.steps:
            raise ValueError(
                f"{self.id} 必须同时写 at 与 size:[正宽像素,正高像素,正厚像素]，不用 points 和 steps，当前 size={self.size}"
            )
        if self.kind not in {"loft", "tube"} and self.segments is not None and self.segments < 8:
            raise ValueError(f"{self.id} 的 segments 必须大于等于8")
        if (self.count > 1) != (self.step is not None):
            raise ValueError("重复件需同时给 count>1 和 step")
        if self.kind == "tube" and not self.radius:
            raise ValueError("tube 需要像素半径")
        if self.kind not in {"tube", "torus"} and self.radius is not None:
            raise ValueError("只有 tube 和 torus 使用 radius")
        return self


class Layer(BaseModel):
    """一层只声明本次新增材料和造型。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    materials: list[Material] = Field(default_factory=list, max_length=64)
    pieces: list[Piece] = Field(min_length=1, max_length=128)


class Projection:
    """1200 × 700 为与渲染分辨率无关的构图单位，镜头位置和视角来自设计输入。"""

    def __init__(self, camera: Camera) -> None:
        self.eye = np.array(camera.eye, dtype=np.float64)
        self.axes = basis(
            unit(np.array(camera.target, np.float32) - np.array(camera.eye, np.float32))
        )
        self.focal = 350 / tan(radians(camera.fov) * 0.5)

    def world(self, point: list[float]) -> list[float]:
        x, y, z = point[:3]
        if z <= 0:
            raise ValueError("画板深度是到镜头的正向距离，必须大于0")
        relative = np.array([(x - 600) / self.focal, (350 - y) / self.focal, 1.0]) * z
        return (self.eye + self.axes @ relative).round(6).tolist()

    def shape(self, piece: Piece) -> tuple[Record, Record]:
        """从同一透视投影反求位置和半径，局部原点放在首截面，便于以后整体动画。"""
        kind = piece.kind
        mesh: Record = {"type": kind}
        instance: Record = {"id": piece.id, "material": piece.material}
        if piece.points:
            start = self.world(piece.points[0])
            local = [np.subtract(self.world(p), start).round(6).tolist() for p in piece.points]
            scale = piece.points[0][2] / self.focal
            if kind == "loft":
                if piece.twist:
                    mesh["twist"] = piece.twist
                if piece.roundStart or piece.roundEnd:
                    mesh.update(roundStart=piece.roundStart, roundEnd=piece.roundEnd)
                dx, dy, _ = local[1]
                if abs(dx) + abs(dy) > 1e-6:
                    mesh["axis"] = [-dy, dx, 0.0]
                mesh["sections"] = [
                    [*v, round(p[3] * p[2] / self.focal, 6), round(p[4] * p[2] / self.focal, 6)]
                    for v, p in zip(local, piece.points, strict=True)
                ]
            else:
                mesh.update(path=local, radius=round((piece.radius or 0) * scale, 6))
            mesh.update(segments=piece.segments or 12, steps=piece.steps or 3)
        else:
            assert piece.at and piece.size
            start = self.world(piece.at)
            scale = piece.at[2] / self.focal
            instance["scale"] = [round(length * scale, 6) for length in piece.size]
            if piece.rotation:
                instance["rotation"] = piece.rotation
            if kind != "box":
                mesh["segments"] = piece.segments or 16
            if kind == "torus":
                # 画板的环平放在 XY，宽高是主圈直径，第三轴为截面厚度。底层网格位于 XZ。
                w, h, thickness = piece.size
                tube = piece.radius or min(0.45, max(0.05, thickness / (w + h)))
                mesh["tube"] = tube
                instance["scale"] = [
                    round(length * scale, 6) for length in (w, thickness / (2 * tube), h)
                ]
                rx, ry, rz = piece.rotation or [0.0, 0.0, 0.0]
                instance["rotation"] = [rx + 90, ry, rz]
        instance["position"] = start
        if piece.step:
            dx, dy, dz = piece.step
            instance.update(
                count=piece.count,
                step=(self.axes @ np.array([dx * scale, -dy * scale, dz])).round(6).tolist(),
            )
        return mesh, instance


def compile_layer(spec: Record, payload: Record) -> Record:
    """复用相同基础网格，几何与实例总预算由 assemble 继续校验。"""
    layer = Layer.model_validate(payload)
    plane = Projection(Camera.model_validate(spec["camera"]))
    parts: Record = {
        "meshes": [],
        "objects": [],
        "arrays": [],
        "materials": [m.model_dump(exclude_unset=True) for m in layer.materials],
    }
    meshes = spec.get("meshes", []).copy()
    for piece in layer.pieces:
        mesh, item = plane.shape(piece)
        existing = next(
            (m["id"] for m in meshes if {k: v for k, v in m.items() if k != "id"} == mesh), None
        )
        if existing is None:
            existing = f"m{len(meshes)}"
            mesh["id"] = existing
            meshes.append(mesh)
            parts["meshes"].append(mesh)
        item["mesh"] = existing
        parts["arrays" if piece.step else "objects"].append(item)
    return parts
