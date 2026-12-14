"""局部构件的参数契约与网格声明。形状和预算仅来自受限输入。"""

from typing import Annotated, Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Material

type Axis = Literal["x", "y", "z"]
type Key = Annotated[str, Field(pattern=r"^[\w.-]{1,24}$")]
type Coord = Annotated[float, Field(ge=-10000, le=10000)]
type Vector = Annotated[list[Coord], Field(min_length=3, max_length=3)]
type Section = Annotated[list[Coord], Field(min_length=5, max_length=5)]
type Profile = Annotated[list[Coord], Field(min_length=2, max_length=2)]
type Kind = Literal["box", "sphere", "cone", "cylinder", "roof", "torus", "loft", "tube", "lathe"]


class Part(BaseModel):
    """部件以局部绝对尺寸设计，放样和管道直接用路径坐标表达位置与朝向。"""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    id: Key
    kind: Kind
    mat: Key
    center: Vector = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    size: Vector | None = None
    rotation: Vector = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    sections: list[Section] | None = Field(default=None, min_length=2, max_length=48)
    path: list[Vector] | None = Field(default=None, min_length=2, max_length=48)
    axis: Axis | None = None
    radius: float | None = Field(default=None, gt=0, le=10000)
    profile: list[Profile] | None = Field(default=None, min_length=2, max_length=64)
    count: int = Field(ge=1, le=32, default=1)
    step: Vector = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    mirror: Axis | None = None
    segments: int | None = Field(default=None, ge=6, le=64)
    steps: int = Field(default=4, ge=1, le=12)

    @model_validator(mode="after")
    def verify(self) -> Self:
        if self.count > 1 and not any(self.step):
            raise ValueError(f"{self.id}: 重复件需给非零 step")
        if self.kind == "loft":
            if not self.sections:
                raise ValueError(f"{self.id}: loft 需要 sections")
            for i, s in enumerate(self.sections):
                if min(s[3:]) <= 0 and (i not in (0, len(self.sections) - 1) or any(s[3:])):
                    raise ValueError(f"{self.id}: 仅首尾可用双零半径")
        elif self.kind == "tube":
            if not self.path or not self.radius:
                raise ValueError(f"{self.id}: tube 需要 path 和 radius")
        elif self.kind == "lathe":
            if not self.profile:
                raise ValueError(f"{self.id}: lathe 需要 profile")
        elif not self.size or min(self.size) <= 0:
            raise ValueError(f"{self.id}: 请给三轴正数 size")
        return self


class Asset(BaseModel):
    """一份可整体替换的有限资产，禁止跨组引用资源。"""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    materials: list[Material] = Field(min_length=1, max_length=64)
    parts: list[Part] = Field(min_length=1, max_length=512)


def template(p: Part, sign: np.ndarray, quality: float) -> Record:
    """按同一质量水位离散细分，保持模型设计的截面、中心线与分支身份。"""
    if p.kind == "box":
        return {"type": "box"}
    if p.kind == "roof":
        return {
            "type": "mesh",
            "vertices": [
                [x, y, z] for z in (-0.5, 0.5) for x, y in [(-0.5, -0.5), (0.0, 0.5), (0.5, -0.5)]
            ],
            "faces": [
                [0, 1, 2],
                [3, 5, 4],
                [0, 3, 1],
                [1, 3, 4],
                [1, 4, 2],
                [2, 4, 5],
                [2, 5, 0],
                [0, 5, 3],
            ],
        }
    swept = p.kind in ("loft", "tube")
    low = 6 if swept else 8
    upper = {"loft": 32, "tube": 14, "sphere": 32, "lathe": 32, "torus": 32}.get(p.kind, 20)
    n = min(48 if swept else 64, max(low, int((p.segments or upper) * quality)))
    decl: Record = {"type": p.kind, "segments": n}
    if swept:
        decl["steps"] = max(1, int(p.steps * quality))
        if p.path and p.kind == "tube":
            decl.update(path=(sign * np.array(p.path)).tolist(), radius=p.radius)
        if p.sections and p.kind == "loft":
            rings = np.asarray(p.sections)
            rings[:, :3] *= sign
            decl["sections"] = rings.tolist()
            if p.axis:
                decl["axis"] = np.eye(3)["xyz".index(p.axis)].tolist()
    elif p.kind == "lathe":
        profile = p.profile or []
        decl["profile"] = profile if sign[1] > 0 else [[x, -y] for x, y in reversed(profile)]
    return decl


def face_count(mesh: Record) -> int:
    """与场景扫掠和旋转面生成器相同的三角计数，预检时不分配顶点内存。"""
    typ = mesh["type"]
    if typ == "mesh":
        return len(mesh["faces"])
    if typ == "box":
        return 12
    n = int(mesh["segments"])
    if typ == "sphere":
        return (n // 2 - 1) * 2 * n
    if typ == "torus":
        return n // 2 * 2 * n
    if typ == "lathe":
        profile = mesh["profile"]
        return n * sum(
            int(a[0] > 0) + int(b[0] > 0) for a, b in zip(profile, profile[1:], strict=False)
        )
    if typ in ("loft", "tube"):
        path: list[list[float]] = mesh["path"] if typ == "tube" else mesh["sections"]
        poles = 0 if typ == "tube" else int(path[0][3] == 0) + int(path[-1][3] == 0)
        return 2 * n * ((len(path) - 1) * int(mesh["steps"]) + 1 - poles)
    return n * (4 if typ == "cylinder" else 2)
