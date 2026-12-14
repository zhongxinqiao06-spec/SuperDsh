"""通用场景布景语言。模型决定空间层次与风格，程序在统一世界坐标中生成实体。"""

from typing import Literal

from pydantic import Field

from toolkits.studio_chat.craft_design import Color, Contract, Lens
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record


class Course(Contract):
    """沿景深、横向或斜向变化的连续构筑物和地貌。"""

    kind: Literal[
        "facade", "gable", "masonry", "ridge", "grove", "colonnade", "span", "terrace", "beacons"
    ]
    side: Literal["left", "right", "both", "back", "cross"]
    near: float = Field(ge=0.12, le=14)
    far: float = Field(ge=0.12, le=16)
    gap: float = Field(ge=0, le=3)
    height: float = Field(gt=0, le=4)
    count: int = Field(ge=1, le=36)
    base: Color
    accent: Color
    irregularity: float = Field(ge=0, le=1)


class Spark(Contract):
    """设计空间中的粒子群或发光轨迹。"""

    kind: Literal["mist", "ribbon", "halo"]
    center: list[float] = Field(min_length=3, max_length=3)
    size: list[float] = Field(min_length=3, max_length=3)
    color: Color
    count: int = Field(ge=1, le=2200)
    direction: list[float] = Field(min_length=3, max_length=3)


class Layout(Contract):
    """指定空间类型、自然密度和室内装饰。旧稿缺少这些字段时仍可重绘。"""

    setting: Literal[
        "interior",
        "meadow",
        "forest",
        "marsh",
        "alpine",
        "urban",
        "heritage",
        "coast",
        "desert",
        "open",
        "legacy",
    ] = "legacy"
    style: Literal["gallery", "studio", "workshop"] = "studio"
    greenery: Color | None = None
    density: float = Field(default=0.65, ge=0, le=1)
    seed: int = Field(ge=0, le=999999)
    courses: list[Course] = Field(min_length=2, max_length=12)
    lettering: list[str] = Field(max_length=10)
    palette: list[Color] = Field(min_length=2, max_length=8)
    lampPower: float = Field(ge=0, le=5)
    dust: list[Spark] = Field(max_length=5)
    solarDisc: bool


_SETUP = """
你是电影置景师。按概念与参考画面构建相机前方整个三维环境，主体另行制作。没有参考时原创相应环境。
优先判断空间类型。必须在输出顶层补充setting、style、greenery和density字段。setting选择interior室内、meadow草地丘陵、forest林地植物园、marsh湿地、alpine山巅高地、urban现代街区、heritage传统低层聚落、coast海岸、desert荒原、open开阔场地。style为gallery展陈、studio摄影工作室或workshop工坊。greenery植被主色，density自然环境密度0~1。按地点选择，禁止把室内、自然空间、历史建筑错设为高楼。无人造灯时lampPower填0。禁止无依据的粒子光环、发光带、纵向道路和文字。
仅urban可使用facade，传统聚落可用gable双坡瓦屋或masonry平顶砌体。侧面房屋的gap是临街面到中轴的距离，沿水岸按近处可见的岸线宽度布置低矮台阶与栏杆。跨越中央的结构要核对投影位置与高度。对照参考图时用多组纵深与不同高低、远处楼体和中景细节，文字取自实际可见招牌，保留远处空气透视。
输出 {seed:0~999999整数,courses:[...],lettering:环境实际有的牌匾短文字字符串数组(单条不超过8字，无文字就空数组),palette:2~8个细节光色数组,lampPower:人造灯光强度0~5,dust:粒子组数组,solarDisc:是否看得到太阳布尔}。颜色全为#RRGGBB。
每个course仅有 {kind,side,near,far,gap,height,count,base,accent,irregularity}。
kind选择 facade精密建筑群、ridge不规则山脊地貌、grove树林、colonnade柱列、span架空梁带支柱与护栏、terrace平台步道、beacons灯柱。side为left/right/both沿左/右/两边纵深延伸，back远处沿水平方向排列，cross单根横跨画面适合span。near与far是最近和最远距离，以主角距离为1，从0.12到14，向远处递增；横向排时取相同。gap是距画面中轴的横向距离，以主角深度处可见全宽为1，0~3。远处背景back的gap填0。
height是物件相对高度，以主角深度处可见全高为1，范围0.001~4。span的height指桥面距地面或水面的高度，请根据主角正下方地面位置与参考推算。count为每侧物体个数整数1~36，irregularity为高低随机程度0~1，base基础材质和accent细节饰面或发光窗格颜色。建设真实的近景边框、引导线、中景、远景地平线与消失点。高密度建筑要使左右近处楼宇延伸出边框，远处大小错落；避免在主体前横穿。自然景观用多层不同深度的山脊和树丛，充分体现阳光与大气透视。2~10组课程，分配密度，避免占满画面。按场景需要选择，绝不要重复造地面与水面。
dust元素 {kind:mist体积内漂浮、ribbon弧形丝带、halo环绕轨迹,center:[画板x,画板y,深度倍率],size:[宽像素,高像素,厚度像素],direction:[每秒向右,向上,向观众的速度像素],count:1~2200整数,color:光色}，正深度倍率0.2~6。最多5组，粒子主体不要比主角亮。1200×700画板左上原点。"""


def layout(task: CreativeSession, lens: Lens) -> Layout:
    def check(data: Record) -> None:
        result = Layout.model_validate(data)
        if any(v.center[2] <= 0 or min(v.size) <= 0 for v in result.dust):
            raise ValueError("粒子深度倍率和三轴范围必须为正")
        if any(
            not text.isprintable() or not text.strip() or len(text) > 12
            for text in result.lettering
        ):
            raise ValueError("牌匾只接受单行短文字")

    plan = Layout.model_validate(task.ask("layout", _SETUP, {"镜头": lens.model_dump()}, check))
    return verify_space(task, lens, plan)


class SpaceReview(Contract):
    """只允许重新判断空间类别，保留原有层次、尺寸与构件。"""

    reason: str = Field(min_length=1, max_length=500)
    setting: str = Field(min_length=1, max_length=20)


def verify_space(task: CreativeSession, lens: Lens, plan: Layout) -> Layout:
    """室内与连续水面可以共存，仅当可能存在空间冲突时交给模型按题意复核。"""
    if plan.setting != "interior" or lens.ground != "water" or task.budget - task.calls < 9:
        return plan

    def resolve(data: Record) -> Layout:
        review = SpaceReview.model_validate(data)
        if review.setting == "legacy":
            raise ValueError("须明确空间类别")
        return Layout.model_validate({**plan.model_dump(), "setting": review.setting})

    def check_review(data: Record) -> None:
        resolve(data)

    try:
        data = task.ask(
            "space-review",
            "镜头采用连续水面，原方案选择室内，渲染将添加室内墙、窗和房间摆设。"
            "根据题意独立判断相机和主体所在的整体环境。只有题意确实要求封闭室内时保留 interior，"
            "否则按意图选择 meadow、forest、marsh、alpine、urban、heritage、coast、desert 或 open。"
            '只返回 {"reason":"依据","setting":"空间类别"}。',
            {
                "导演概念": lens.concept,
                "原空间": plan.setting,
                "环境层": [g.kind for g in plan.courses],
            },
            check_review,
            attempts=1,
        )
    except InvalidCandidate:
        task.save("space-verification", {"changed": False, "reason": "复核答复无效，保留原布景"})
        return plan
    current = resolve(data)
    task.save(
        "space-verification",
        {
            "changed": current != plan,
            "before": plan.setting,
            "after": current.setting,
            "reason": data["reason"],
        },
    )
    return current
