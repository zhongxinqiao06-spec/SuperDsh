"""在初稿前冻结独立于候选网格的结构约束。重做只能更改实现，不能降低验收要求。"""

from math import sqrt
from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from toolkits.studio_chat.craft_design import Contract, Lens
from toolkits.studio_chat.creative_session import CreativeSession, Record

type _Key = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,35}$")]
type _Size = Annotated[float, Field(ge=0.01, le=5000)]
type _Triple = Annotated[list[float], Field(min_length=3, max_length=3)]


class FormTarget(Contract):
    """世界坐标轴、首个原型包络尺寸、沿正向的最大横截宽度。尺寸只比较比例。"""

    id: _Key
    axis: _Triple
    kind: Literal["long", "normal", "free"]
    size: list[_Size] = Field(min_length=3, max_length=3)
    sections: list[Annotated[list[float], Field(min_length=2, max_length=2)]] = Field(
        min_length=3, max_length=9
    )
    cavity: Literal["none", "through", "bowl", "open"]

    @field_validator("sections", mode="before")
    @classmethod
    def analytic_sections(cls, raw: object) -> object:
        """只展开设计者明确选择的解析截面，任意自定义截面原样交给检查器。"""
        if isinstance(raw, str) and raw in {"constant", "ellipsoid"}:
            return [
                [u, 1.0 if raw == "constant" else 2 * sqrt(u * (1 - u))]
                for u in (0.1, 0.3, 0.5, 0.7, 0.9)
            ]
        return raw

    @model_validator(mode="after")
    def check(self) -> Self:
        """拒绝零方向、倒序截面、非归一化宽度以及只测同一小段的声明。"""
        norm = sum(x * x for x in self.axis)
        if not 1e-8 <= norm <= 1e8:
            raise ValueError(f"{self.id} 的主轴必须是有限非零向量")
        prev = 0.0
        for u, w in self.sections:
            if not prev < u < 1 or not 0 < w <= 1:
                raise ValueError(f"{self.id} 截面位置须在0和1之间递增，宽度在(0,1]")
            prev = u
        if self.sections[0][0] > 0.25 or prev < 0.75 or max(w for _, w in self.sections) < 0.75:
            raise ValueError(
                f"{self.id} 截面要覆盖两端及最宽处。首站≤0.25、末站≥0.75，按最宽站归一，最大宽度应为1。当前最大值 {max(w for _, w in self.sections):.5g}，等粗时用 constant。"
            )
        if self.kind == "free" and self.cavity == "none" and max(self.size) > 2 * min(self.size):
            raise ValueError(f"{self.id} 有明显长轴或薄面，需要明确 long 或 normal")
        return self


class Branch(Contract):
    """按设计身份声明同根的分枝，重复原型按实际展开数计。"""

    root: _Key
    arms: list[_Key] = Field(min_length=1, max_length=18)
    count: int = Field(ge=2, le=32)
    sharedRoot: bool = Field(default=False, exclude_if=lambda v: not v)
    fused: bool = Field(default=False, exclude_if=lambda v: not v)
    # 两个独立枝件按负向、正向排列。普通多分枝保持旧合同。
    opposedAxis: Literal["x", "y", "z"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class Bearing(Contract):
    """受载件和其下直接接触的支撑集合。"""

    load: _Key
    bases: list[_Key] = Field(min_length=1, max_length=18)


def seat_depth(shaft: list[float], head: list[float], axis: int) -> float:
    """同轴直柱端面的外缘刚好落入椭球的深度，用有理化公式避免小半径下的相消。"""
    ratio = max(shaft[i] / head[i] for i in range(3) if i != axis)
    if not 0 < ratio < 1:
        raise ValueError("直柱端面超出椭球")
    return head[axis] / 2 * ratio**2 / (1 + sqrt(1 - ratio**2))


class Structure(Contract):
    """强制覆盖所有核心件，不允许在重做时靠删除约束通过。"""

    forms: list[FormTarget] = Field(min_length=1, max_length=18)
    branches: list[Branch] = Field(max_length=12)
    supports: list[Bearing] = Field(max_length=12)

    def bind(self, plan: Record) -> None:
        """在设计身份空间校验关系，拒绝空图、孤立名称及重复关系。"""
        members = {m["id"]: m for m in plan.get("members", [])}
        core = {k for k, m in members.items() if m.get("tier") == "core"}
        names = {f.id for f in self.forms}
        if not core or names != core or len(names) != len(self.forms):
            raise ValueError("forms 须逐件且仅包含全部核心 ID " + str(sorted(core)))
        forms = {f.id: f for f in self.forms}
        constrained: set[str] = set()
        for f in self.forms:
            if members[f.id].get("endFit"):
                if f.kind != "long" or sum(x != 0 for x in f.axis) != 1:
                    raise ValueError("双端安装的连接件须为正交长轴件")
                heads = {j["parent"] for j in plan["joints"] if j["child"] == f.id}
                if len(heads) != 2 or heads - names:
                    raise ValueError("双端安装需有端件独立尺寸")
                assembly = {f.id, *heads}
                if len(assembly) != 3 or constrained & assembly:
                    raise ValueError("双端安装不可重复约束同一件")
                constrained.update(assembly)
                if any(forms[key].cavity != "none" for key in assembly):
                    raise ValueError("带空腔的安装件缺少有效接触面")
                if members[f.id]["endFit"] == "seat":
                    axis = next(i for i, v in enumerate(f.axis) if v)
                    if any(
                        seat_depth(f.size, forms[h].size, axis) >= f.size[axis] / 2 for h in heads
                    ):
                        raise ValueError("嵌合深度须小于轴长的一半")
            expected = {"ring": "through", "basin": "bowl", "vessel": "open"}.get(
                members[f.id].get("profile")
            )
            if f.cavity == "open" and (
                expected != "open" or f.axis[0] or f.axis[2] or f.axis[1] <= 0
            ):
                raise ValueError("open 只用于正 Y 轴敞口的有壁容器 vessel")
            if expected and f.cavity != expected:
                raise ValueError(f"{f.id} 的设计要求 {expected} 空腔")
        for rows in (
            [(b.root, b.arms) for b in self.branches],
            [(s.load, s.bases) for s in self.supports],
        ):
            seen: set[str] = set()
            for key, others in rows:
                family = {key, *others}
                if key in seen or len(family) != len(others) + 1 or family - members.keys():
                    raise ValueError(
                        f"分叉或支撑含重复、自引用或未声明 ID {key} {others}。每个原型只填一次，即便 count>1。不同挂点的附件是独立连接，无共同分出点不列 branches。"
                    )
                seen.add(key)
        fused_members: set[str] = set()
        for b in self.branches:
            if b.fused:
                group = {b.root, *b.arms}
                if (
                    not b.sharedRoot
                    or not 2 <= len(b.arms) <= 3
                    or group - core
                    or group & fused_members
                    or any(
                        m.get("continuous") and (k in group or m.get("parent") in group)
                        for k, m in members.items()
                    )
                    or any(
                        (members[k].get("count") or 1) != 1
                        or forms[k].cavity != "none"
                        or members[k].get("endFit")
                        for k in group
                    )
                    or any(
                        members[a].get("joint") != "touch"
                        or members[a].get("parent") != b.root
                        or members[a].get("continuous")
                        for a in b.arms
                    )
                    or any(s.load in group and group.intersection(s.bases) for s in self.supports)
                ):
                    raise ValueError(
                        "fused 仅允许共根实心核心件及其两到三条独立 touch 分枝，不可兼作承托或重复焊接"
                    )
                fused_members.update(group)
            if b.sharedRoot and (members[b.root].get("count") or 1) != 1:
                raise ValueError("共根分叉必须有一个明确的根部实例")
            if b.opposedAxis and (
                len(b.arms) != 2 or b.count != 2 or (members[b.root].get("count") or 1) != 1
            ):
                raise ValueError("有向分叉需要一条根与两件分立的单枝")
            expected_count = sum(members[k].get("count") or 1 for k in b.arms)
            if b.count != expected_count:
                raise ValueError(f"{b.root} 分枝总数需与原计划一致，应为 {expected_count}")


_RULES = """
有壁容器 vessel 必须 cavity=open，轴[0,1,0]。插入物独立，不得把插入和侧面挂接当成自下承重。supports 只表示沿重力直接托住上方实体，普通附着、悬浮、肢体关节一律不作重力支承。
真实共根且必须一体光顺的三通或四通，在 branches 项同时给 sharedRoot:true,fused:true，要求根和各枝均为单个实心核心件，分枝均直接 touch 根，不兼作彼此的承托。普通接触、活动关节不能 fused。
你是三维造型结构设计师。在生成任何几何前独立确定验收标准。本阶段不写具体网格。真正从同一个点附近分出的枝在 branches 加 sharedRoot:true；位于不同挂点的附件不能冒充。只返回
优先使用主体本身局部坐标设计，沿世界轴放置的构件可自动计算中心和剖面。支撑、普通双端接合、镜像对称和共根分叉要分清，两端各连接一个物体的连接杆不属于分叉。
{forms:[{id,axis:[x,y,z],kind:"long"或"normal"或"free",size:[宽,高,纵深],sections:[[0.1,0.6],[0.5,1],[0.9,0.6]],cavity:"none"或"through"或"bowl"或"open"}],branches:[{root,arms:[直接分枝ID],count:总枝数}],supports:[{load,bases:[直接支撑ID]}]}。
forms 必须且只包含每个 core 一次。世界坐标 X向右、Y向上、Z指向观者，与画板纵轴相反。size 按画板像素统一比例，给出摆好姿态后单个原型沿世界XYZ轴的包围盒三边长，重复件只取第一件，勿把整组跨度当单件。
axis 给出直线主趋势或法向。long 取最长主轴，normal 取薄面法向或旋转盘轴，free 只给没有明显主轴的近等轴体或弯曲得没有单一主方向的结构；细长或宽薄件必须指定方向。开口容器的正向指向开口，圆环或贯通孔取孔轴。ring 必须 through，basin 必须 bowl。
sections 每项是沿轴从负端到正端的相对位置和该处最大横宽/最宽截面横宽，3~9项，位置严格在(0,1)且递增，必须覆盖靠近两端和最宽处，宽度在(0,1]，最宽处接近1。按真实结构设计收腰、鼓起、转折及薄边。薄面沿法向测厚度内的截面，不用正视图的剪影宽度。
必须逐项考虑有无分叉和承重，适用时列出直接关系，不适用时填空数组。枝根需贴合且方向可分，arms 可含一个重复组，count 按设计展开后的总枝数。支撑在受载件下方且与它直接接触，不列隔件、不把侧面装饰列为支撑。每个 root 或 load 只写一次，仅使用已存在的设计ID。约1400 tokens。
"""


def define_structure(
    task: CreativeSession,
    lens: Lens,
    plan: Record,
    *,
    draft: bool = False,
    brief: Record | None = None,
) -> Structure:
    """独立设计阶段只读分镜和装配意图，绝不从已有几何反推合格阈值。"""

    def validate(raw: Record) -> None:
        Structure.model_validate(raw).bind(plan)

    answer = task.ask(
        "core-design",
        _RULES
        + """
标准解析体请直接选 sections:"ellipsoid"（球或沿主轴的椭球）或 sections:"constant"（等截面直柱和长方体），程序会精算各站截面。其余自定义造型才用数组。连续曲体从负端到正端用5~9站表达轮廓，保留最厚处、分叉根的收束和细端，勿用等粗柱代替。宽薄片 normal.sections 必须按厚度轴从背面穿过中面到正面采样，通常两侧较小、中间较宽，可用 ellipsoid；绝不能填从根尖单调衰减的弦向剪影，根到尖的 outline 留给独立造型阶段。连续生长、同一实体的共根薄片与主干须明确 sharedRoot:true 和 fused:true，避免后续被当作独立拼件。主件轴正向指向分叉。
有 chains 的每段，axis 指向节段远端。size 的每边需容得下轴长乘相应单位方向分量绝对值，再留截面厚度。容器开口沿Y，矮宽、偏心或近等轴容器用 free，只有确实显著竖长才用 long。
下方“必填清单”逐个生成 forms，数量必须完全相等，不要为其他件输出 forms。截面建议取0.1、0.3、0.5、0.7、0.9，不使用0和1作为采样位置。未倾斜时长轴沿最大边，薄面法向沿最小边，按摆放后的世界尺寸核对。若有明确朝相反两侧伸展的分枝，分别给出独立ID，在 branches 对应项加 opposedAxis 为 x、y 或 z 且 arms 顺序为负侧、正侧。
branches 默认 []，没有明确的共根分叉绝不填写占位。普通接合、串接、孔洞、圆周阵列、单根斜杆都不是分叉。有分叉才写 root，arms 是枝条，count 为各枝原型的实例数之和，不含 root，至少2。supports 默认 []，只有真实的底座、托架或支脚从下承重才声明，排除装饰连接、铰链、悬挂、飞行和生物自身肢体连接。不得创建未列出的 ID。""",
        {
            "造型": lens.silhouette,
            **({"需按实际零件核算的独立角色与有向比例": brief} if brief else {}),
            "装配接点，每行[子件,父件,关系]，touch不等于承重": [
                [m["id"], m.get("parent"), m.get("joint", "free")]
                for m in plan["members"]
                if m.get("parent")
            ],
            **(
                {
                    "有序节段，axis 从近端朝远端，kind 用 long，size 是含倾斜的世界包络": plan[
                        "chains"
                    ]
                }
                if plan.get("chains")
                else {}
            ),
            **({"明确指定的附加接点": plan["joints"]} if plan.get("joints") else {}),
            **(
                {
                    "相对容器口沿的插入目标": {
                        m["id"]: m["insertPose"] for m in plan["members"] if m.get("insertPose")
                    }
                }
                if any(m.get("insertPose") for m in plan["members"])
                else {}
            ),
            **(
                {
                    "局部特征，区域影响轴向截面，表面效果不制网": {
                        m["id"]: m["features"] for m in plan["members"] if m.get("features")
                    }
                }
                if any(m.get("features") for m in plan["members"])
                else {}
            ),
            "可用于分叉和支撑的全部ID及数量": {
                m["id"]: m.get("count") or 1 for m in plan["members"]
            },
            "非核心件说明，仅用于推理支撑，不放入forms": {
                m["id"]: m["shape"] for m in plan["members"] if m["tier"] != "core"
            },
            "必填清单": {
                m["id"]: [m.get("profile"), m["shape"]]
                for m in plan["members"]
                if m["tier"] == "core"
            },
            "forms仅允许且必须逐个包含这些ID": [
                m["id"] for m in plan["members"] if m["tier"] == "core"
            ],
        },
        validate,
        attempts=min(3, max(1, task.budget - task.calls - (4 if draft else 0))),
    )
    targets = Structure.model_validate(answer)
    task.save("structure-initial-targets" if draft else "core-targets", targets.model_dump())
    return targets
