"""局部直角坐标实体装配。只在最后将完整装配统一构图，深度不会改变零件尺寸。"""

from math import atan2, degrees, hypot, sqrt
from typing import Annotated, Literal

import numpy as np
from pydantic import Field

from toolkits.studio_chat.art_framing import frame_subject
from toolkits.studio_chat.craft_design import Contract, Lens
from toolkits.studio_chat.craft_pattern import Orbit, repeat_radial
from toolkits.studio_chat.craft_sculpt import _tessellate
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Material, _rotation, prepare_rest

_Id = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[\w.-]+$")]
_Value = Annotated[float, Field(ge=-1000, le=1000)]
_Length = Annotated[float, Field(gt=0, le=1000)]
_Vector = Annotated[list[_Value], Field(min_length=3, max_length=3)]


class _Piece(Contract):
    id: _Id
    material: _Id
    orbit: Orbit | None = None


class _Placed(_Piece):
    at: _Vector
    rotation: _Vector = Field(default_factory=lambda: [0.0, 0.0, 0.0])


class _Block(_Placed):
    kind: Literal["box"]
    size: list[_Length] = Field(min_length=3, max_length=3)


class _Round(_Placed):
    kind: Literal["sphere", "cylinder", "cone", "torus"]
    size: list[_Length] = Field(min_length=3, max_length=3)
    segments: int = Field(default=24, ge=8, le=48)


class _Lathe(_Placed):
    kind: Literal["lathe"]
    profile: list[Annotated[list[_Value], Field(min_length=2, max_length=2)]] = Field(
        min_length=2, max_length=64
    )
    segments: int = Field(default=28, ge=8, le=48)


class _Beam(_Piece):
    kind: Literal["beam"]
    points: list[_Vector] = Field(min_length=2, max_length=2)
    width: _Length


class _Curve(_Piece):
    segments: int = Field(default=12, ge=6, le=48)
    steps: int = Field(default=4, ge=1, le=8)
    caps: bool = True


class _Tube(_Curve):
    kind: Literal["tube"]
    points: list[_Vector] = Field(min_length=2, max_length=48)
    radius: _Length


class _Loft(_Curve):
    kind: Literal["loft"]
    points: list[Annotated[list[_Value], Field(min_length=5, max_length=5)]] = Field(
        min_length=2, max_length=48
    )
    axis: _Vector | None = None
    twist: float = Field(default=0, ge=-3600, le=3600)
    roundStart: bool = False
    roundEnd: bool = False


_Solid = Annotated[_Block | _Round | _Beam | _Lathe | _Tube | _Loft, Field(discriminator="kind")]


class _Plan(Contract):
    materials: list[Material] = Field(min_length=1, max_length=64)
    pieces: list[_Solid] = Field(min_length=1, max_length=40)
    hologram: list[_Id] = Field(default_factory=list, max_length=32)
    yaw: float = Field(default=0, ge=-70, le=70)


def _component(p: _Solid) -> tuple[Record, Record]:
    obj: Record = {"id": p.id, "material": p.material, "position": [0.0, 0.0, 0.0]}
    mesh: Record = {"type": p.kind}
    if isinstance(p, _Beam):
        a, b = np.asarray(p.points)
        x, y, z = b - a
        length = float(np.linalg.norm(b - a))
        if length < 1e-5:
            raise ValueError("梁的两端不能重合")
        mesh["type"] = "box"
        obj.update(
            position=((a + b) * 0.5).tolist(),
            scale=[p.width, length, p.width],
            rotation=[degrees(atan2(z, hypot(x, y))), 0.0, degrees(atan2(-x, y))],
        )
    elif isinstance(p, (_Tube, _Loft)):
        points = np.array(p.points)
        obj["position"] = points[0, :3].tolist()
        points[:, :3] -= points[0, :3].copy()
        mesh.update(
            p.model_dump(exclude={"id", "material", "orbit", "kind", "points"}, exclude_none=True)
        )
        mesh["path" if isinstance(p, _Tube) else "sections"] = points.tolist()
    else:
        obj.update(position=p.at, rotation=p.rotation)
        if isinstance(p, _Lathe):
            mesh.update(profile=p.profile, segments=p.segments)
        else:
            obj["scale"] = p.size
            if isinstance(p, _Round):
                mesh["segments"] = p.segments
                if p.kind == "torus":
                    w, h, d = p.size
                    if 2 * h >= min(w, d):
                        raise ValueError(f"{p.id} 环管直径须小于总宽与总深各自的一半")
                    # 底层主半径为 0.5，反解截面半径和三轴比例，使外包尺寸保持不变。
                    t = min(0.45, max(0.05, 0.5 * h / (sqrt(w * d) - h)))
                    mesh["tube"] = t
                    obj["scale"] = [w / (1 + 2 * t), h / (2 * t), d / (1 + 2 * t)]
    return mesh, obj


def _orient(obj: Record, yaw: float) -> None:
    # 先应用部件姿态，再应用偏航。万向节锁时取 z=0 的等价分解。
    if yaw:
        turn = _rotation([0.0, yaw, 0.0])
        obj["position"] = (turn @ np.array(obj["position"])).tolist()
        matrix = turn @ _rotation(obj.get("rotation", [0.0, 0.0, 0.0]))
        c = hypot(matrix[0, 0], matrix[1, 0])
        y = atan2(-matrix[2, 0], c)
        if c > 1e-6:
            x, z = atan2(matrix[2, 1], matrix[2, 2]), atan2(matrix[1, 0], matrix[0, 0])
        else:
            x, z = atan2(-matrix[1, 2], matrix[1, 1]), 0.0
        obj["rotation"] = [degrees(x), degrees(y), degrees(z)]


def solid_assembly(lens: Lens, data: Record) -> Record:
    """编译正交局部草图并整体适配目标构图，保留世界 Y 朝上、Z 朝观者。"""
    plan = _Plan.model_validate(data)
    spec = lens.world()
    spec["effects"]["hologram"] = plan.hologram
    spec.update(
        materials=[m.model_dump(exclude_unset=True) for m in plan.materials], meshes=[], objects=[]
    )
    for piece in plan.pieces:
        shape, obj = _component(piece)
        mesh = next(
            (m for m in spec["meshes"] if {k: v for k, v in m.items() if k != "id"} == shape), None
        )
        if mesh is None:
            mesh = {"id": f"solid.{len(spec['meshes'])}", **shape}
            spec["meshes"].append(mesh)
        obj["mesh"] = mesh["id"]
        group = {"objects": [obj]}
        if piece.orbit:
            if max(map(abs, piece.orbit.center)) > 1000:
                raise ValueError(f"{piece.id} 的环形枢轴超出局部坐标范围")
            group = repeat_radial(group, piece.orbit, piece.orbit.center)
        for item in group["objects"]:
            _orient(item, plan.yaw)
            # 仅平移整个装配至镜头前，为统一构图提供正深度。
            item["position"] = (
                np.array(item["position"]) + np.array(spec["camera"]["target"]) * 10
            ).tolist()
            spec["objects"].append(item)
    _tessellate(spec)
    if len(prepare_rest(spec)[1].triangles) > 18500:
        raise ValueError("主角面数超预算")
    return frame_subject(spec, lens.subject())
