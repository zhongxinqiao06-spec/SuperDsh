"""造型前的结构设计。分离硬连接、套合与独立组件，约束后续测量的语义。"""

from typing import Literal, Self

from pydantic import Field, model_validator

from toolkits.studio_chat.craft_articulation import Articulation, validate_chains
from toolkits.studio_chat.craft_design import Contract, Lens
from toolkits.studio_chat.craft_insert import Insertion
from toolkits.studio_chat.craft_outline import outline
from toolkits.studio_chat.craft_role_graph import DETAILS, expand_details, role_graph
from toolkits.studio_chat.craft_topology import (
    FEATURE_GUIDE,
    Features,
    check_continuity,
    check_features,
)
from toolkits.studio_chat.craft_trace import trace
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record


class Member(Contract):
    """单个视觉特征对应一个造型零件，可标注需要接触的父件。"""

    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,35}$")
    shape: str = Field(min_length=1, max_length=230)
    parent: str | None = None
    joint: Literal["free", "touch", "inside", "clearance", "insert"] = "free"
    insertPose: Insertion | None = Field(default=None, exclude_if=lambda v: v is None)
    show: bool = False
    count: int | None = Field(default=None, ge=1, le=32)
    profile: Literal["volume", "sheet", "rod", "ring", "basin", "vessel"] | None = None
    tier: Literal["core", "support", "detail"] | None = None
    faces: int | None = Field(default=None, ge=4, le=18500)
    features: Features = Field(default_factory=list, exclude_if=lambda v: not v)
    continuous: bool | None = Field(default=None, exclude_if=lambda v: v is None)
    endFit: Literal["face", "seat"] | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def physical(self) -> Self:
        """附属外观和局部曲面始终留在本实物下。"""
        check_features(self.shape, self.features)
        if self.insertPose is not None:
            if self.joint != "insert":
                raise ValueError("insertPose 只用于 joint=insert 的插入物")
            if self.insertPose.offset is not None and (self.count or 1) > 1:
                raise ValueError("逐件指定偏心插入位置时请拆为独立身份")
        return self


class Joint(Contract):
    """多端连接的附加约束。允许经一件中间支撑传力，保留直接连接的独立测量。"""

    child: str
    parent: str
    end: Literal["start", "end", "body", "auto"] = "auto"
    via: str | None = None


class Blueprint(Contract):
    """有向无环装配关系和辨识特征，实际修改前按模型生成的对象再次核对。"""

    proportions: str = Field(min_length=1, max_length=700)
    members: list[Member] = Field(min_length=1, max_length=26)
    joints: list[Joint] = Field(default_factory=list, max_length=12)
    chains: list[Articulation] = Field(
        default_factory=list, max_length=8, exclude_if=lambda v: not v
    )

    @model_validator(mode="after")
    def check(self) -> Self:
        """按装配顺序限定父件必须已存在，防止自引用和祖先循环。"""
        seen: set[str] = set()
        vessels: set[str] = set()
        for part in self.members:
            if part.id in seen:
                raise ValueError("零件ID重复 " + part.id)
            if part.joint != "free" and not part.parent:
                raise ValueError("有连接的零件必须声明父件 " + part.id)
            if part.parent is not None and part.parent not in seen:
                raise ValueError("父件必须位于子件之前 " + part.id)
            if part.joint == "insert" and part.parent not in vessels:
                invalid = [
                    p.id
                    for p in self.members
                    if p.joint == "insert"
                    and not any(v.id == p.parent and v.profile == "vessel" for v in self.members)
                ]
                raise ValueError(
                    f"{invalid} 的父件没有可插入的容器开口。若是关节、安装或一般连接，逐件把 joint 从 insert 改为 touch，保留真实端点。"
                )
            if part.joint == "insert" and any(
                {j.parent, j.child} == {part.id, part.parent} for j in self.joints
            ):
                repeated = [
                    (j.child, j.parent)
                    for j in self.joints
                    if any(
                        p.joint == "insert" and {p.id, p.parent} == {j.child, j.parent}
                        for p in self.members
                    )
                ]
                raise ValueError(
                    f"部分插入和刚性贴合冲突。保留 members 的 insert 时，必须从顶层 joints 删除以下所有条目 {repeated}。保留其余非冲突件。"
                )
            if part.profile == "vessel":
                if part.tier != "core" or (part.count or 1) != 1 or part.continuous:
                    raise ValueError("有壁敞口容器须为一个独立核心实体")
                vessels.add(part.id)
            seen.add(part.id)
        if any(m.continuous for m in self.members):
            check_continuity([m.model_dump() for m in self.members])
        if self.chains:
            validate_chains(self.model_dump())
        links: set[tuple[str, str, str, str | None]] = set()
        for item in self.joints:
            path = [item.child, item.parent] + ([item.via] if item.via is not None else [])
            if len(set(path)) != len(path) or set(path) - seen:
                raise ValueError(f"多端关系包含未知或重复件 {path}")
            sig = (item.child, item.parent, item.end, item.via)
            if sig in links:
                raise ValueError(f"多端关系重复 {path}")
            links.add(sig)
        for m in self.members:
            if m.endFit is None:
                continue
            pair = [j for j in self.joints if j.child == m.id]
            if (
                m.profile != "rod"
                or m.continuous
                or len(pair) != 2
                or {j.end for j in pair} != {"start", "end"}
                or len({j.parent for j in pair}) != 2
                or any(j.via for j in pair)
            ):
                raise ValueError(
                    "endFit 仅用于正交杆件的两个直接安装端，需分别指定 start/end 与不同端件"
                )
            keys = {m.id, *(j.parent for j in pair)}
            if any(
                t.tier != "core"
                or (t.count or 1) != 1
                or t.joint in ("inside", "clearance", "insert")
                for t in self.members
                if t.id in keys
            ):
                raise ValueError("双端安装受约束的三件必须是单独核心件，不可声明完全包含或避让")
        return self


_PLAN = """
在制作三维主体之前先做工业设计与形态分析。只输出{proportions:比例与关键外轮廓描述,members:[{id:英文短标识,shape:几何和位置提示,parent:已出现的父零件ID或null,joint:关系,show:布尔值}]}。
每个ID必须能落地为一件可测的独立实物。一个连续主体只列一件。表面透光、图案或明暗色带不要拆成悬空件。对于环形或直线重复的一组，给同一原型一个ID，在shape注明数量、轴心、间距或张角。避免把不直接相邻的零件标为touch，隔着第三件时只能连接中间件。清楚标注内外次序和侧别。
以1200×700画板为准，x向右y向下，z正值朝观者。确定主体长宽比例、最厚部位、末端方向与前后层次，精确规划连接处的三维位置、尺寸和承重，避免所有特征同平面。不要把背景、环境粒子、标签或灯光写成零件。忽略界面控件。
只规划主角自身可单独制作的实体，排除地点、布景、其他独立物体和不独立的截面渐变。按实际需要列出1~18个重要几何件。仅有单件时禁止添加辅助件或拆分连续面。整体与局部不可重复占用同一体积。分叉的根和各枝、拓扑不同的左右件、逐段串联的实体分别列出，不能用单一折返曲线代替多个端头。id仅英文字母起始、数字或下划线。joint可选insert(细长独立件部分穿过有壁容器的开口，parent 为 vessel，不写额外接触)，或选free(无连接)、touch(两个表面必须贴合)、inside(完全在外罩内部，局部插入不算)、clearance(需要活动间隙，不得对同一接触面再声明贴合)。只有free可以没有父件，父件在前，禁止闭环。对最有辨识度的1~8件设show=true，确保正面或斜面可见。
在members元素里为重复组补count(2~32)，相同数量的子组与父组仅在逐个对应时用touch。重要件补profile，只选vessel(一个正Y向上、有底和内外壁的敞口或收颈器物，含底、腹、肩、颈、唇缘，仅一件core，不拆内壁。不同位置或高度的插入物分列独立ID，逐件用insert)、volume(有体积的厚实主体)、sheet(宽薄片面)、rod(细长杆)、ring(中间贯通的圆环)、basin(单侧敞口、从中心到边缘有连续凹曲面的旋转体，网状骨架不算)。不适用则省略，profile会被用于检查实际几何，主体功能曲面优先于装饰。约1200 tokens。
"""


def validated_plan(raw: Record) -> Record:
    """初始清单和结构返修共用装配与面数合同，防止修订绕过首次校验。"""
    model = Blueprint.model_validate(raw)
    if sum(m.tier == "core" for m in model.members) > 18:
        raise ValueError("最多 18 个核心设计件，其余划分为支撑或细节")
    if any(not (m.tier and m.faces) for m in model.members) or not any(
        m.tier == "core" for m in model.members
    ):
        raise ValueError("每个实物必须设计 tier 与 faces，至少一个核心件 core")
    result = model.model_dump()
    for member in result["members"]:
        for key in ("count", "profile"):
            if member[key] is None:
                member.pop(key)
    return result


def blueprint(
    task: CreativeSession, lens: Lens, *, attempts: int = 4, brief: Record | None = None
) -> Record:
    """无法取得有效装配图时显式标记缺失，供主体验收停止后续制作。"""

    graph = role_graph(brief)

    def validate(raw: Record) -> None:
        current = validated_plan(expand_details(raw, graph))
        if brief is None:
            return
        # 只约束模型在独立设计中已经命名的关键段。仍允许新增之前漏掉的必要构件。
        path_ids = [c["parts"] for c in current.get("chains", [])]
        missing = [
            r["parts"] for r in brief["roles"] if r.get("parts") and r["parts"] not in path_ids
        ]
        if missing:
            raise ValueError(
                f"请将每个有序节段逐件列为 core，并给顶层 chains 的相同有序 parts 和各节 lengths。缺少 {missing}"
            )

    path = trace(task.reference, lens)
    try:
        data = task.ask(
            "assembly-plan",
            DETAILS
            if graph
            else _PLAN
            + FEATURE_GUIDE
            + """
先列父件，再列子件。每一项都是一个能量测的构件。一个角色可由多个串联件组成。请用短字段表达，不写设计过程。
多个实枝从同一接点伸出时，每一枝均单独取名，直接 touch 根部，不用 count 合并；各枝末端的附加件只接各自枝端。肢体的不同挂点不是共根分叉。连续区域、表面图案和粒子尾迹均归所属实体的 features。
若独立清单有 parts，沿用所有具名节段 ID，按近端到远端逐个给独立 core，后段 touch 前段，顶层用 chains:[{parts:[依序2~8个节段ID],lengths:[每段轴长]}]。每条链角色不再重复出现在 members 中。折角由后续方向向量计算。末端团块和附着物另列，接到末段。其余连续长杆和枝叶不要写 chains。
insert 专指部分穿入有内壁容器开口的独立实物。由你逐件指定 insertPose:{depth:[最小,最大],offset:[x,z],tilt:[最小,最大]}。深度是口沿到最低点除以容器总外高，0<最小≤最大<1。offset 可省略，否则为开口平面的偏移除以对应内口半径，平方和<1。tilt 可省略，长轴与竖直方向的夹角在0至小于90度。不得再用 joints、supports 重写插入关系。插入物上的附加件 touch 所属件。
若确实要将同一连续曲面沿长轴分成两段制作，两段均列单个 core、直接 touch，子段设 continuous:true。只在两段端面能共用一圈、无需独立运动时声明，普通贴合、交叉及分叉连接均不设。对单个不分枝的连续主件优先用 features。
增加两类设计信息，本阶段约 2200 tokens。先判断近看最容易失真的关键曲面、比例、孔洞和端头，主体结构优先于场景装饰。
两端装配时 child 应是有首尾的杆件或曲线件，两个 parent 分别是端部实体。start/end 指 child 的局部负端/正端，球面等无方向件只能用 body。普通对称安装或双端装配不能申报共根分叉。
每个 members 元素必须加 tier 与 faces。tier 取 core（决定外形的核心件）、support（连接承重）、detail（次要细节）。自主决定每件期望的三角面数 faces，整数 4~18500，重复组按整组总量。主体全部展开总预算 18500，按结构重要性和曲率分配，大比例复杂核心曲面优先，小重复件宜简洁。平面盒体只需12面。高面数不能代替正确的截面、轮廓和接点。标明核心件的分段、附着部位与局部变化，禁止用厚块、圆球代替复杂的薄壳或外轮廓。
顶层另加 joints 数组，每项格式 {"child":"已有ID","parent":"另一已有ID","end":"start"}，end 可选 start、end、body、auto，最多12项。需要两端接合的结构分别声明两个端点和对应的支撑，支持不同父件。多级装配可以用 via 表示中间件ID。必须使用已声明的真实成员，子件、父件和中间件各不相同。无明确约束则空数组。重复组须逐一有相同连接含义，勿把内外件、不同支撑下的实例混成一组。
""",
            {
                "设计": lens.model_dump(),
                **({"可执行装配": graph} if graph else {}),
                **(
                    {
                        "核心原型ID，按各自姿态设计三轴尺寸，不可遗漏或用同名次要件代替": [
                            k
                            for r in brief["roles"]
                            if r["core"]
                            for k in r.get("parts", [r["id"]])
                        ]
                    }
                    if brief
                    else {}
                ),
                **(
                    {
                        "独立角色与接口，尽量复用对应ID。一个角色可有多段，允许补充缺失实物，不可跳过中间件": brief
                    }
                    if brief
                    else {}
                ),
                "前景测量[x,中线y,半高]": outline(task.reference, lens.rect),
                **(
                    {
                        "实测中轴[x,y,z,半径]": path,
                        "约束": "整条中轴由单一连续主件实现，按参考辨明两端朝向，以截面位置为准，单独列出附属结构，禁止视觉特效、内核和拖尾作为实体。",
                    }
                    if path
                    else {}
                ),
            },
            validate,
            attempts=attempts,
        )
    except InvalidCandidate:
        task.save("assembly-unavailable", {"reason": "结构图不合法，禁止按未确认的关系自动贴合"})
        return {}
    return validated_plan(expand_details(data, graph))
