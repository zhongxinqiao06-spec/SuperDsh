"""先设计可漫游整景，装配组共用世界坐标、支撑面和镜头空间。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_effects import SceneEffects
from toolkits.studio_chat.scene_geometry import Camera, Light
from toolkits.studio_chat.surface_types import Surface

type Vec = Annotated[
    list[Annotated[float, Field(ge=-3000, le=3000)]], Field(min_length=3, max_length=3)
]
type Name = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,17}$")]
type Color = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")]


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, str_strip_whitespace=True
    )


class Slot(Contract):
    """base 为原型底部中心。只有模板可以重复，所有副本共享局部坐标。"""

    id: Name
    design: str = Field(min_length=1, max_length=300)
    base: Vec
    size: Vec
    shape: Literal["box", "cylinder", "sphere", "cone"] = "box"
    detail: bool = False
    count: int = Field(ge=1, le=60, default=1)
    step: Vec = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    variation: float = Field(ge=0, le=0.65, default=0.0)
    jitter: Vec = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    on: Name | None = None
    color: Color
    emission: float = Field(ge=0, le=3, default=0)
    surface: Surface | None = None
    hologram: bool = False

    @model_validator(mode="after")
    def bounds(self) -> Self:
        if min(self.size) < 0.01 or max(self.size) * (1 + self.variation) > 1000:
            raise ValueError(f"{self.id} 三边须为正且变化后不超过1000")
        if self.count > 1 and not any(self.step):
            raise ValueError(f"{self.id} 重复时要给非零步长")
        return self


class WorldPlan(Contract):
    """模型交付的总体设计。一次冻结后，资产作者无权改动总图。"""

    title: str = Field(min_length=1, max_length=40)
    concept: str = Field(min_length=1, max_length=500)
    action: str = Field(min_length=1, max_length=240)
    seed: int = Field(ge=0, le=2**63 - 1, default=0)
    cameras: list[Camera] = Field(min_length=4, max_length=4)
    background: Color
    horizon: Color
    ambient: float = Field(ge=0, le=1)
    light: Light
    effects: SceneEffects
    slots: list[Slot] = Field(min_length=2, max_length=24)

    @model_validator(mode="after")
    def check_layout(self) -> Self:
        seen: dict[str, Slot] = {}
        if self.effects.hologram:
            raise ValueError("请在对应组内标注 hologram，不填写 effects.hologram")
        for item in self.slots:
            if item.id in seen:
                raise ValueError("装配组id重复")
            if item.on:
                support = seen.get(item.on)
                if not support or support.count not in {1, item.count}:
                    raise ValueError(f"{item.id} 的支撑须在之前声明且为单件或同数量")
            seen[item.id] = item
        focus = self.slots[0]
        if focus.count != 1 or not focus.detail:
            raise ValueError("第一项是唯一主演整体，必须 count=1 且 detail=true")
        if sum(s.detail for s in self.slots) > 6:
            raise ValueError("精修原型不超过6组")
        if sum(s.count for s in self.slots) > 220:
            raise ValueError("整景原型展开总数不超过220，留出装配余量")
        if len({tuple(c.eye) for c in self.cameras}) != 4:
            raise ValueError("四个机位必须有不同位置")
        return self


PLAN_GUIDE = """
你是整片的导演、美术和三维世界规划师。以创作一个极有感染力、真实有层次的可探索场景为目标。
先想象最终电影画面、空间分布和运动路径，再统一设计可从多角度观看的完整世界。首轮只需空间布局，完整结构交由下一阶段分别精修。
输出紧凑的单个JSON，总计不超过3500 tokens，无额外字段：
{title:中文名,concept:空间组织/消失点/层次/光色设计,action:主演动作及方向和节奏,seed:整数,
cameras:[主机位,辅助斜侧,辅助不同高度,三秒运镜末端],background:天顶色,horizon:地平线色,ambient:0至1,
light:{direction:物体指向光源的三维向量,intensity:0~3,color:光色,shadows:true},effects:{...},slots:[...]}
所有颜色为#RRGGBB。右手世界坐标，+Y朝上，建议从+Z看向-Z，右方+X，广度覆盖相机侧后。机位均为{eye:[x,y,z],target:[x,y,z],fov:垂直度数25~80}。
注意每个相机到主演的距离、可见宽高和前景遮挡。主角完整在画内，构图匹配参考及用户意图，画面有引导线、近景纹理、中景叙事、远景轮廓，镜头沿可通行区域缓慢运动。侧机位也能看到主体及场景。所有相机留足空隙。
slots是2~24个装配组。第一项必须是唯一运动主体整体（不要把特效、附属部分、背景当主角；单个整体可含很多部件），不可重复。为第一项及最重要的几组设置detail:true，最多6组，其余做成有质感的基础形。重要重复结构用一整套原型沿世界向量复制，避免拆成零散不相连的单件。
每组 {id:唯一短英文名,design:明确物种或对象与造型、细节、朝向、材质和颜色,base:[x,y,z]底面中心,size:[宽,高,深]完整尺寸,shape:粗模形状box/sphere/cone/cylinder,color:色值}。
可选detail:true、emission:0~3、hologram:true、on:前面支撑组id(自动贴顶,水平位置保持世界坐标)、count:1~60、step:[dx,dy,dz]每次复制的增量、variation:0~0.65随机等比尺寸变化、jitter:[x,y,z]随机偏移幅度。
可选surface:{kind:grid/stripes/dots/grain/gradient/radial/label,color:色值,repeat:[水平和垂直次数各1~128],fill:0~1,density:0~1,emission:0~8,label才写text:12字以内}。展开总数不超220，精修组重复宜少于20，环境多用富有设计感的材质，避免单调塑料色。
effects仅可写 bloom:0~3, fog:{color,density:按世界尺度取稀薄密度,height,falloff:0~3}, water:{level,color,wave:0~1,reflectivity:0~1}, pointLights:[{position:[x,y,z],color,radius:照到目标的半径,intensity:0~20}], particles:[{kind:mist/ribbon/halo,center:[x,y,z],size:[宽,高,深],count:1~4096,color,radius:世界半径,velocity:[x,y,z],intensity:0~10}]。灯和粒子场各最多8组，粒子总数<=8192，半径应细小。无水不写water。
光与影、冷与暖、疏与密要有变化，地面和远景不要漏空，延伸到相机背后，避免只有正面布景。明确开放的空间保留合理留白。
水体只由effects.water表现，禁止再放置代表水体的实体。三维空间中的平行线靠相机自然透视收敛，绝不要人为沿远方外扩或缩小。用相同start深度、count、step保持有装配关系的阵列一致。分清每件与整列尺寸，避免阵列自相交。底面base的Y对齐实际承托面；on只能用于完全接触且等数量的组或单个支撑。场景向相机后方延伸足够深。若参考主体从左右横贯画面，长轴通常为X，Z才是进深，必须核对。放置主角时估算画幅高度=相机距离×2×tan(fov/2)，宽约为高度的1.71倍。
"""


def propose(task: CreativeSession, index: int) -> WorldPlan:
    """两套整景均从原始意图出发，避免第二案照抄第一案的空间失误。"""
    approaches = (
        "以最有辨识度的主体轮廓和有层次的电影广角构图组织整景。",
        "以能实际穿行的空间、真实明暗、前后遮挡和精细的环境叙事组织整景。",
    )

    def check(data: Record) -> None:
        WorldPlan.model_validate(data)

    return WorldPlan.model_validate(
        task.ask(
            f"world-plan-{index}", PLAN_GUIDE, {"创作方向": approaches[index]}, check, attempts=3
        )
    )
