"""三维效果的声明式输入。所有坐标均为世界空间，颜色统一为 sRGB。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

_Coord = Annotated[float, Field(ge=-10000, le=10000)]
_Vector = Annotated[list[_Coord], Field(min_length=3, max_length=3, fail_fast=True)]
_Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
_Id = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[\w.-]+$")]


class _Effect(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Water(_Effect):
    """水平反射面。bounds 以最小 X、最小 Z、最大 X、最大 Z 定义作用区域。"""

    level: _Coord
    color: _Color = "#093252"
    wave: float = Field(ge=0, le=1, default=0.28)
    reflectivity: float = Field(ge=0, le=1, default=0.82)
    bounds: list[_Coord] | None = Field(min_length=4, max_length=4, default=None, fail_fast=True)

    @model_validator(mode="after")
    def check_bounds(self) -> Self:
        if self.bounds:
            x0, z0, x1, z1 = self.bounds
            if x0 >= x1 or z0 >= z1:
                raise ValueError("水面范围需要正的长与宽")
        return self


class Fog(_Effect):
    """世界高度 height 以下为均匀介质，以上密度按 falloff 衰减。"""

    color: _Color
    density: float = Field(ge=0, le=3)
    height: _Coord = 0
    falloff: float = Field(ge=0, le=3, default=0.0)


class PointLight(_Effect):
    """有界点光，radius 为影响半径。"""

    position: _Vector
    color: _Color
    radius: float = Field(ge=0.01, le=1000)
    intensity: float = Field(ge=0, le=20, default=3.0)


class ParticleField(_Effect):
    """弥散、下凹弧带与起伏椭圆环。后两者使用速度绝对值最大分量控制前进或反向。"""

    kind: Literal["mist", "ribbon", "halo"] = "mist"
    center: _Vector
    size: list[Annotated[float, Field(gt=0, le=10000)]] = Field(
        min_length=3, max_length=3, fail_fast=True
    )
    count: int = Field(ge=1, le=4096)
    color: _Color
    velocity: _Vector = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    radius: float = Field(ge=0.001, le=50, default=0.025)
    intensity: float = Field(ge=0, le=10, default=2.0)
    seed: int = Field(ge=0, le=999999, default=1)


class SceneEffects(_Effect):
    """所有特效可独立配置，空的灯光和粒子集合不消耗采样预算。"""

    water: Water | None = None
    fog: Fog | None = None
    pointLights: list[PointLight] = Field(max_length=8, default_factory=list, fail_fast=True)
    particles: list[ParticleField] = Field(max_length=8, default_factory=list, fail_fast=True)
    bloom: float = Field(ge=0, le=3, default=0.55)
    grade: (
        list[
            Annotated[
                list[Annotated[int, Field(ge=0, le=255)]], Field(min_length=17, max_length=17)
            ]
        ]
        | None
    ) = Field(default=None, min_length=3, max_length=3)
    hologram: list[_Id] = Field(max_length=64, default_factory=list, fail_fast=True)

    @model_validator(mode="after")
    def check_budget(self) -> Self:
        if self.grade and any(channel != sorted(channel) for channel in self.grade):
            raise ValueError("调色曲线须单调递增")
        if sum(field.count for field in self.particles) > 8192:
            raise ValueError("粒子总数超过 8192")
        if len(set(self.hologram)) != len(self.hologram):
            raise ValueError("全息材质 ID 重复")
        return self
