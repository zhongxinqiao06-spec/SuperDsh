"""以画板、地平线和相对景深统一构图。坐标规则与具体题材、镜头分辨率无关。"""

from math import atan, cos, radians, sin, tan
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from toolkits.studio_chat.art_framing import Subject
from toolkits.studio_chat.craft_outline import outline
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import Light

type Color = Annotated[str, Field(pattern="^#[a-fA-F0-9]{6}$")]


class Contract(BaseModel):
    """拒绝路径、脚本、NaN 和未定义的结构字段。"""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Lens(Contract):
    """平视消失线与同深度落地点控制透视。"""

    title: str = Field(min_length=1, max_length=70)
    concept: str = Field(min_length=1, max_length=1100)
    rect: list[float] = Field(min_length=4, max_length=4)
    silhouette: str = Field(min_length=1, max_length=800)
    form: Literal["organic", "assembly"]
    builder: Literal["general", "humanmake"] = Field(
        default="general", exclude_if=lambda v: v == "general"
    )
    motion: Literal["wave", "rigid"]
    horizonY: float = Field(ge=-100, le=690)
    groundY: float = Field(ge=0, le=1400)
    fov: float = Field(ge=20, le=90)
    sky: Color
    horizon: Color
    fog: Color
    extinction: float = Field(ge=0, le=2)
    ambient: float = Field(ge=0.01, le=1)
    sun: Light
    bloom: float = Field(ge=0, le=3)
    ground: Literal["water", "solid"]
    floorColor: Color
    wave: float = Field(ge=0, le=1)
    reflection: float = Field(ge=0, le=1)

    def subject(self) -> Subject:
        return Subject(rect=self.rect, depth=20, silhouette=self.silhouette)

    @model_validator(mode="after")
    def check(self) -> Self:
        self.subject()
        if self.groundY <= self.horizonY + 8:
            raise ValueError("groundY 需在地平线以下，须比 horizonY 大至少9")
        if sum(v * v for v in self.sun.direction) < 1e-6:
            raise ValueError("主灯方向不能为零")
        return self

    def world(self) -> Record:
        """主体中心正深度定义为 20 个世界单位，其余长度按焦距从画面反解。"""
        f = 350 / tan(radians(self.fov) * 0.5)
        angle = atan((self.horizonY - 350) / f)
        h = (self.groundY - self.horizonY) * 20 * cos(angle) / f
        effects: Record = {
            "bloom": self.bloom,
            "fog": {
                "color": self.fog,
                "density": self.extinction / 20,
                "height": h,
                "falloff": 1 / max(1, h),
            },
        }
        if self.ground == "water":
            effects["water"] = {
                "level": 0,
                "color": self.floorColor,
                "wave": self.wave,
                "reflectivity": self.reflection,
            }
        return {
            "camera": {
                "eye": [0, h, 0],
                "target": [0, h + 20 * sin(angle), -20 * cos(angle)],
                "fov": self.fov,
            },
            "width": 768,
            "height": 448,
            "samples": 1,
            "background": self.sky,
            "horizon": self.horizon,
            "ambient": self.ambient,
            "light": self.sun.model_dump(),
            "effects": effects,
        }


_DIRECTOR = """
额外输出 builder。唯一核心主体是着装的成年全身人物时选 humanmake，人体由独立人体工具制作，环境仍由通用工具生成。其他主体包括动物、器物、植物、机械、纯场景及多人群像都选 general，配景里有人也不能把别的主角改成人。
按给定题意担任美术总监。目标是有真实纵深、材质、复杂形体和光线层次的电影级三维场景。
有图请从远处平行线汇聚点推算horizonY，勿把天际轮廓误认作消失线。按主体深度推地平面，靠近地面的物件落点必须正确。严格区分图中真实结构与透光渐变、背景和辉光，不能凭空添加发光内核或支架。无图时近看复杂部件可用偏侧的视角，主体占画幅最长维度约一半到三分之二。按题意明确选择真实的空间环境、尺度与光源。
看参考时忽略屏幕浮层，仔细测量透视和主体轮廓，无图则原创构图。仅输出以下扁平JSON字段。
title:短标题，concept:150字以内写环境、前中远景的关系、关键特征、运动和主色。形体和空间用可见证据。
画板横1200纵700左上原点。rect:[主体最左x,最上y,最右x,最下y]，仅围住一个完整主角及其连接零件，不含环境辉光，四周留空。
silhouette:写明主角物种或结构、朝向、比例、局部解剖、材质、连接点和动作规律。form:可连续弯曲生物取organic，多部件器物取assembly。motion:柔性游动用wave，整体运动用rigid。
horizonY:远处平视消失线的纵像素，groundY:与主体相同深度的正下方地面或水面位置纵像素，比horizonY大至少9，近地机位两者之差较小，fov:20~90垂直视角。
sky:上空色，horizon:地平线色，fog:大气色，extinction:到主体距离的消光光学厚度0~2，过大会发灰。ambient:0.01~1，sun:{direction:[x,y,z],intensity:0~3,color:色值,shadows:true}，方向从物体指向太阳，X右Y上Z朝观众。bloom:0~3。
ground:水面用water，其他用solid。floorColor:基础地面或水体色，wave:水波强度0~1，reflection:水反射强度0~1，无水时填0。颜色值一律#RRGGBB。全部字段必填。
"""


def direct_world(task: CreativeSession) -> Lens:
    def verify(result: Record) -> None:
        Lens.model_validate(result)

    lens = Lens.model_validate(task.ask("lens", _DIRECTOR, {}, verify))
    measured = outline(task.reference, lens.rect)
    if not measured:
        return lens
    left, top, right, bottom = lens.rect
    width = right - left
    # 轮廓在裁剪边界未闭合时，扩大检索范围，避免把残缺的局部送入雕刻步骤。
    if measured[0][0] > left + 4 and measured[-1][0] < right - 4:
        return lens
    extended = outline(
        task.reference,
        [
            max(0, left - width * 0.5),
            max(0, top - (bottom - top) * 0.15),
            min(1200, right + width * 0.5),
            min(700, bottom + (bottom - top) * 0.15),
        ],
    )
    if not extended:
        return lens

    def check(data: Record) -> None:
        if set(data) != {"rect", "silhouette"}:
            raise ValueError("仅修正轮廓与边界框")
        fresh = Lens.model_validate({**lens.model_dump(), **data})
        a, b, c, d = fresh.rect
        if a > measured[0][0] + 4 or c < measured[-1][0] - 4 or d < top or b > bottom:
            raise ValueError("原有主体的主要轮廓不能被裁去")

    corrected = task.ask(
        "extent",
        "分镜的主体包围框疑似截断。结合整张参考和扩展测量重新核对主角首尾、所有突出部和实际厚度。"
        "返回 {rect:[左,上,右,下],silhouette:精准的体型各部比例、材质、空间关系与连接位置}。"
        "画板1200×700，忽略界面、背景与脱离实体的发光粒子。测量是[x,中心y,半高]，可能夹杂背景。",
        {"初始分镜": lens.model_dump(), "扩展测量": extended},
        check,
    )
    # 校正坐标系混用。仅在原窗口触边且扩展路径跨过同一截面时沿连续轮廓补齐。
    a, b, c, d = corrected["rect"]
    for side, edge in ((0, left), (-1, right)):
        x, y, r = measured[side]
        near = min(extended, key=lambda e: abs(e[0] - x))
        end = extended[side][0]
        if (
            abs(x - edge) <= 4
            and abs(near[0] - x) < width * 0.1
            and abs(near[1] - y) <= r + near[2]
        ):
            if side == 0 and end < a and a - end <= width * 0.6:
                a = end
            if side == -1 and end > c and end - c <= width * 0.6:
                c = end
    task.save(
        "extent-check",
        {
            "before": lens.rect,
            "model": corrected["rect"],
            "measured": extended,
            "after": [a, b, c, d],
        },
    )
    return Lens.model_validate({**lens.model_dump(), **corrected, "rect": [a, b, c, d]})
