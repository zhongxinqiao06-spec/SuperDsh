"""HumanMake 只接收成年着装人物的结构化外观与动作设计，不接受外部资产、脚本或路径。"""

from typing import Literal

from pydantic import Field

from toolkits.studio_chat.craft_design import Color, Contract
from toolkits.studio_chat.humanmake_pose import Pose


class HumanDesign(Contract):
    """衣着始终覆盖上身和下身。身高以厘米计，角度以本人左右和度数表达。"""

    pose: Pose = Field(default_factory=Pose)
    grips: dict[Literal["hand.L", "hand.R"], Literal["foot.L", "foot.R"]] = Field(
        default_factory=dict, exclude_if=lambda v: not v
    )
    goal: Literal["stand", "gesture", "stride", "bend", "free"] = "free"
    stature: float = Field(ge=145, le=205, default=173)
    build: float = Field(ge=0.85, le=1.2, default=1)
    hair: Literal["crop", "swept", "bob"] = "swept"
    outfit: Literal["jacket", "sport", "knit"] = "jacket"
    skin: Color = "#cb8862"
    hairColor: Color = "#38241f"
    top: Color = "#b34131"
    pants: Color = "#23354d"
    shoes: Color = "#34241c"
    background: Color = "#e8e5df"
    view: Literal["front", "back", "side", "threeQuarter"] = "threeQuarter"

    def grip_map(self) -> dict[str, str]:
        """复制给通用动作求解器，不能通过可变别名绕过手和脚的枚举。"""
        return {str(k): str(v) for k, v in self.grips.items()}

    def palette(self) -> dict[str, str]:
        """层次颜色由 Flash 选择的衣料、肤色与发色派生。"""

        def mix(a: str, b: str, t: float) -> str:
            return "#" + "".join(
                f"{round(int(a[i : i + 2], 16) * (1 - t) + int(b[i : i + 2], 16) * t):02x}"
                for i in (1, 3, 5)
            )

        return dict(
            skin=self.skin,
            hair=self.hairColor,
            locks=mix(self.hairColor, "#b17d5e", 0.14),
            lips=mix(self.skin, "#812e27", 0.52),
            eyes="#f0e9d9",
            iris="#2c211d",
            pupil="#191317",
            coat=self.top,
            cuffs=mix(self.top, "#1e181b", 0.34),
            edge=mix(self.top, "#fff2df", 0.77),
            pants=self.pants,
            belt=mix(self.pants, "#14121c", 0.55),
            boots=self.shoes,
            sole=mix(self.shoes, "#141420", 0.6),
        )


DESIGN_RULES = """
你是 HumanMake 人物造型师。输出单个原创着装成年人的 JSON 设计。除人物以外的道具和环境由通用工具负责，禁止另加任何字段。
{goal:stand自然站立/gesture举手/stride迈步/bend俯身/free其他动作,stature:145~205厘米,build:身宽倍数0.85~1.2,hair:crop短发/swept侧分/bob齐颈,outfit:jacket短外套/sport运动装/knit针织,skin:肤色,hairColor:发色,top:上衣色,pants:长裤色,shoes:鞋色,background:背景色,view:front/threeQuarter/side/back,pose:{bend,lean,turn,nod,look,left:{...},right:{...}}}。颜色均为 #RRGGBB。选择一个枚举值，不要返回说明。
角度均为度数。left 是本人左侧（正视画面右侧），right 是本人右侧（正视画面左侧），背视投影相反，换镜头不交换本人左右。正Y向上，正Z向前。bend前倾[-25,90]，lean向本人左倾[-35,35]，turn胸朝本人左转[-65,65]，nod低头[-50,60]，look头向本人左转[-85,85]。left、right 各自使用以下字段，未提及的角度可以省略。
raiseSide上臂从下垂向外抬[0,175]，forward向前抬臂[-55,160]，elbow屈肘[0,155]，swivel屈肘朝向[-150,150]，0朝前，正向身体内侧，负向外侧，侧展后令前臂朝上选负值。palm前臂旋转[-150,150]，从自然内向转到朝前约90度。wrist屈腕[-70,70]。pinch拇指和食指捏合[0,1]，0自然松弛，1闭合。抓点与支撑由程序按意图求解，预先设计脚底着地、屈膝方向和肩膝错开的姿势。hip大腿向前抬[-40,130]，spread腿侧展[-15,70]，knee屈膝[0,155]，ankle踝背屈[-50,50]。
由你决定具体姿态和服装。保持平衡，肩腕不穿躯干，脚位可信。gesture 至少一个腕高过肩，bend 躯干明显前倾，stride 双脚应前后错开。目标忠实于原题，修订不准降低原目标。"""
