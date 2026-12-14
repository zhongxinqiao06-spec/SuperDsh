"""限于网格生成前的装配与结构修改。保留原稿，先对整个新方案做完整性校验。"""

from math import hypot
from typing import Self

from pydantic import Field, model_validator

from toolkits.studio_chat.craft_articulation import Articulation
from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_expectations import RoleId
from toolkits.studio_chat.craft_lineage import Split, audit_splits, split_sources, validate_lineage
from toolkits.studio_chat.craft_plan import Joint, Member, validated_plan
from toolkits.studio_chat.craft_targets import Bearing, Branch, FormTarget, Structure
from toolkits.studio_chat.craft_topology import FEATURE_GUIDE
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.workspace import encode, sha


class DesignEdit(Contract):
    """成员与截面按 ID 整项覆盖。跨件关系需要同时替换整表，避免两个父件或悬空引用。"""

    members: list[Member] = Field(default_factory=list, max_length=26)
    forms: list[FormTarget] = Field(default_factory=list, max_length=18)
    retire: list[RoleId] = Field(default_factory=list, max_length=26)
    lineage: list[Split] = Field(default_factory=list, max_length=9, exclude_if=lambda v: not v)
    chains: list[Articulation] | None = Field(
        default=None, max_length=8, exclude_if=lambda v: v is None
    )
    joints: list[Joint] | None = Field(default=None, max_length=12)
    branches: list[Branch] | None = Field(default=None, max_length=12)
    supports: list[Bearing] | None = Field(default=None, max_length=12)
    proportions: str | None = Field(default=None, min_length=1, max_length=700)

    @model_validator(mode="after")
    def unique(self) -> Self:
        """拒绝同一次修订中重复写入或同时删除和写入同一件。"""
        keys = [m.id for m in self.members] + list(self.retire)
        if len(keys) != len(set(keys)) or len({f.id for f in self.forms}) != len(self.forms):
            raise ValueError("禁止重复写入、先删后加同一件")
        return self


def _ordered(members: dict[str, Record]) -> list[Record]:
    result: list[Record] = []
    pending = dict(members)
    while pending:
        ready = [k for k, v in pending.items() if v.get("parent") not in pending]
        if not ready:
            raise ValueError("修订后父子关系循环")
        result.extend(pending.pop(k) for k in ready)
    return result


def design_signature(plan: Record, targets: Structure) -> str:
    """签名仅比较有建模意义的字段，忽略说明、面数和数组重排，避免重复投票。"""
    nodes = {
        m["id"]: {
            k: m.get(k)
            for k in ("profile", "count", "parent", "joint", "tier", "continuous", "endFit")
        }
        for m in plan["members"]
    }
    for m in plan["members"]:
        if m.get("insertPose"):
            nodes[m["id"]]["insertPose"] = m["insertPose"]
    forms = targets.model_dump()
    if plan.get("chains"):
        forms["chains"] = plan["chains"]
    for f in forms["forms"]:
        norm = max(map(abs, f["axis"]))
        f["axis"] = [round(v / norm, 8) for v in f["axis"]]
    for row in forms["branches"]:
        if not row.get("opposedAxis"):
            row["arms"].sort()
    for row in forms["supports"]:
        row["bases"].sort()
    relations = {k: sorted(v, key=encode) for k, v in {**forms, "joints": plan["joints"]}.items()}
    return sha(encode([nodes, relations]))


def apply_design_edit(
    plan: Record, targets: Structure, edit: DesignEdit, *, lineage: list[Record] | None = None
) -> tuple[Record, Structure]:
    """原子校验装配、角色保留与几何约束。可选审计列表仅在全部通过后追加。"""
    history = lineage if lineage is not None else []
    sources = split_sources(plan, targets, edit.retire, edit.lineage, history)
    members = {row["id"]: row for row in plan["members"]}
    if set(edit.retire) - members.keys():
        raise ValueError("只能撤销待修清单中已知的成员")
    for k in edit.retire:
        del members[k]
    members.update({item.id: item.model_dump() for item in edit.members})
    if not {f.id for f in targets.forms if f.id not in sources} <= {
        key for key, item in members.items() if item.get("tier") == "core"
    }:
        raise ValueError("不能删除、降级核心件。真实一拆多须同时提交 retire 与 lineage 显式映射")
    data = {**plan, "members": _ordered(members)}
    if edit.proportions is not None:
        data["proportions"] = edit.proportions
    if edit.joints is not None:
        data["joints"] = [j.model_dump() for j in edit.joints]
    if edit.chains is not None:
        data["chains"] = [c.model_dump() for c in edit.chains]
    revised = validated_plan(data)
    for chain in plan.get("chains", []):
        if not any(
            c["parts"] == chain["parts"] and chain.keys() <= c.keys()
            for c in revised.get("chains", [])
        ):
            raise ValueError("不可取消已声明的节段链、次序或节长折角约束")
    current = {m["id"]: m for m in revised["members"]}
    for previous in plan["members"]:
        item = current.get(previous["id"], {})
        if previous.get("insertPose") and (
            previous["parent"] != item.get("parent")
            or not previous["insertPose"].keys() <= (item.get("insertPose") or {}).keys()
        ):
            raise ValueError("不可取消插入姿态的父件、深度或已声明的偏移与倾角")
        if (
            previous.get("tier") == "core"
            and previous["id"] not in sources
            and (item.get("count") or 1) < (previous.get("count") or 1)
        ):
            raise ValueError("不可减少核心件实例数量，拆成独立分枝请使用 lineage")
        if previous.get("endFit") and not item.get("endFit"):
            raise ValueError("不得取消已指定的双端安装约束")
        if previous.get("continuous") and (
            not item.get("continuous") or previous["parent"] != item.get("parent")
        ):
            raise ValueError("不可删除或转移已声明的连续接缝")
    forms = {f.id: f for f in targets.forms if f.id not in sources}
    forms.update({f.id: f for f in edit.forms})
    updated = Structure(
        forms=list(forms.values()),
        branches=targets.branches if edit.branches is None else edit.branches,
        supports=targets.supports if edit.supports is None else edit.supports,
    )
    updated.bind(revised)
    replacements = {s.source: s.parts for s in edit.lineage if s.kind == "fork"}
    for branch in targets.branches:
        arms = [k for a in branch.arms for k in replacements.get(a, [a])]
        if (branch.opposedAxis or branch.sharedRoot) and not any(
            b.root == branch.root
            and b.count == branch.count
            and b.arms == arms
            and (not branch.opposedAxis or b.opposedAxis == branch.opposedAxis)
            and (not branch.sharedRoot or b.sharedRoot)
            and (not branch.fused or b.fused)
            for b in updated.branches
        ):
            raise ValueError("两侧分支不可删除、换序或撤销有向约束和已声明的共根关系")
    proposed = audit_splits(plan, targets, revised, updated, edit.lineage)
    validate_lineage(revised, updated, [*history, *proposed])
    if proposed:
        before, after = design_signature(plan, targets), design_signature(revised, updated)
        history.extend({**row, "before": before, "after": after} for row in proposed)
    return revised, updated


_FIX = (
    FEATURE_GUIDE
    + """
真实共根分叉在 branches 加 sharedRoot:true，保留已明确的方向、fused 和根端约束。只有部分插入有壁开口容器（profile=vessel、cavity=open）才用 joint=insert，并给 insertPose:{depth:[下限,上限],offset:[x,z],tilt:[下限,上限]}，深度按容器外高归一，偏移按内口半径归一，倾角以竖直为0度。普通安装、附着和关节用 touch。
保留未被质疑的原有 features 与 continuous 声明。只允许连续段的两个单件核心成员用 continuous:true 直接贴合。原比例中的分子、分母不可颠倒，程序给出的测量与尺寸建议只对指定绑定成立，仍需核对原意。
仅修正空间设计，禁止生成网格。对照原题、参考、独立要求与问题，修正主次、拓扑、部件数量、方向、宽厚与装配。只输出 JSON 增量
{members:[完整替换或新增的装配成员],forms:[完整替换或新增的核心形态],retire:[删除ID],lineage:[本轮核心拆分映射],branches:[全量],chains:[全量],supports:[全量],joints:[全量],proportions:新总述}。
未改变的字段直接省略。members、forms 每项按 id 整项替换，包括 features 和已声明的 insertPose。其他关系数组若给出则替换整表。不得靠改名、换描述、删掉原要求或改面数规避问题。不能把同一段体积计入两个连续部件。以用户题意为准。
仅当一个旧核心原型确实应展开为多件，才同时写 retire:["旧ID"] 和 lineage:[{source:"旧ID",kind:"fork"或"chain",parts:["全新ID1","全新ID2"]}]。原ID不得保留，新的每件均是 count=1 的 core 且各有同名 forms，保留 show、区域和表面特征。曾拆分的身份严禁重用。原件的外接子件、joints、承托须改接对应新件。
fork 必须保持原父件和原有实例数量，全部新枝逐一 touch 原父，branches 同序写 {root:原父,arms:parts,count:枝数,sharedRoot:true}。若旧件有指向父件的 end 接点，每个新枝须在 joints 分别声明相同端。chain 限单原型拆段，首段继承原父端，后段逐一 touch 前段，原 start 和 end 分别接到首段和末段。chains 全量项 {parts:[近至远ID],lengths:[每段长度],angles:[相邻折角度数]}，伸直为0度，角数比段数少一项。不要把普通左右附件算成共根分枝。
members 格式 {id,shape,parent:父件ID或null,joint:free/touch/inside/clearance/insert,show:布尔,tier:core/support/detail,faces:4~18500}，可选 profile:rod/sheet/volume/ring/basin/vessel 和 count:2~32。仅 core 各有一个 forms，格式 {id,axis:[x,y,z],kind:long/normal/free,size:[世界宽,高,深],sections:[[沿轴位置,相对横宽]至少3组],cavity:none/through/bowl/open}。正Y向上，正Z向观者。size 是一件的世界包络。用同一尺度。分叉必须拆成可独立验收的枝，必要时给出每件的 shape 与直连接点。
branches 每项 {root,arms:[独立分枝ID],count:总枝数}。两侧分开的双枝可加 opposedAxis:x/y/z，arms按负向再正向，已有有向约束保持不变。supports 每项 {load,bases:[下方直接承托件ID]}。joints 每项 {child,parent,end:start/end/body/auto}，允许 via 中间件。承托、分叉和普通贴合互不代替。禁止臆造无关附件。
增量必须能够在既有表上直接应用。请在输出前逐项自检以下硬限制
1. 除 lineage 明确的一拆多外，retire 仅允许删除现有非核心 id，原核心件保留原 id、tier 和数量。原稿未修改的整行请省略，严禁重写整份清单。未改变的原有 forms 自动保留。新增或提升核心件时必须同步增加同名 forms。只在 forms 内填写 cavity。所有成员的 faces 合计最多18500，给新增件留出预算。
2. 表格上限为 members 26 项，forms 18 项，joints 12 项，supports 12 项，branches 12 项，chains 8 项。普通单端接触可直接用 parent 和 joint=touch，原有 joints 的端点约束必须保留。supports 只写垂直下方的直接承托，普通附属件、肢体、悬挂不写。分支数量按实际展开数。
3. 每个 forms 的 sections 至少三站，建议位置 0.1、0.3、0.5、0.7、0.9，严禁位置0或1。每站宽度必须大于0且不超过1，最宽取1。薄件 normal 沿最小边，长件 long 沿最大边。max(size)>2*min(size) 禁用 free。
4. 先保证角色存在且数量正确，再按冲突给出的上下界逐个计算尺寸。保持未被指出有误的几何约束。只交修订字段，避免重复输出，约2400 tokens。
只有一根实际分出多枝的构造才能新增 branches。对称装配、普通串联不能写分叉表。start/end 仅适用于有明确首尾路径的子件，其余用 body 接触。新设计的主次比例应按世界轴约束与原要求一致，重新验算实际尺寸。
"""
)


_LOCAL_FIX = """
若只是修正尺寸、方向、比例、截面或文字，首选紧凑格式。只返回
{adjust:{实体ID:{size:[x,y,z]}},proportions:"同步总体设计"}。
改包络不改截面。按需另填 axis、kind、shape。只有确需重塑轮廓时才写 sections，保留真实收尖、鼓起和收腰。把渐变改成等粗须明确改写 shape。
上述字段只填需要更改的项。不要复述其他表。既有ID、姿态、链长、连接、承托和分叉表自动继承。链中每个节点用 long 及指向远端的轴。只有需要拆分、增件、变更拓扑或插入约束才使用完整增量，不能混用。地面不加入 supports，勿为链内接点和 insert 重写 joints。
"""


def local_edit(plan: Record, targets: Structure, raw: Record) -> DesignEdit:
    """局部形态修改只写模型明确选中的字段，装配和身份留给完整修订协议。"""
    if "adjust" not in raw:
        return DesignEdit.model_validate(raw)
    changes = raw["adjust"]
    if raw.keys() - {"adjust", "proportions"} or not isinstance(changes, dict) or not changes:
        raise ValueError("adjust 仅能配合 proportions 提交，改动关系请用完整增量")
    members = {m["id"]: m for m in plan["members"]}
    forms = {f.id: f for f in targets.forms}
    delta: Record = {"members": [], "forms": []}
    lengths: Record = {}
    allowed = {"size", "axis", "kind", "sections", "shape"}
    if plan.get("chains"):
        allowed.add("length")
    if "proportions" in raw:
        delta["proportions"] = raw["proportions"]
    for key, data in changes.items():
        if key not in members:
            raise ValueError(
                f"adjust.{key} 非实体。链角色不能作整件，只改对应各节的 length 与 size。可选实体为 {list(members)}"
            )
        if not isinstance(data, dict) or not data or data.keys() - allowed:
            raise ValueError(
                f"adjust.{key} 只能修改已知实体的 size、axis、kind、sections、shape。请删除多余字段 {sorted(data.keys() - allowed) if isinstance(data, dict) else ''}，保留英文键名。"
            )
        if "shape" in data:
            delta["members"].append({**members[key], "shape": data["shape"]})
        if "length" in data:
            lengths[key] = data["length"]
        fields = {k: v for k, v in data.items() if k not in {"shape", "length"}}
        if fields:
            if key not in forms:
                raise ValueError(f"{key} 非核心件，只能调整外形文字")
            original = forms[key]
            if (
                "sections" in fields
                and data.get("shape", members[key]["shape"]) == members[key]["shape"]
            ):
                profile = [w for _, w in original.sections]
                updated = FormTarget.model_validate({**original.model_dump(), **fields})
                widths = [w for _, w in updated.sections]
                if max(profile) - min(profile) > 0.25 and max(widths) - min(widths) < 0.01:
                    raise ValueError(
                        f"{key} 的原截面有明显起伏。仅改尺度时省略 sections，确要等粗请同步改写 shape。"
                    )
            delta["forms"].append({**original.model_dump(), **fields})
    if lengths:
        unresolved = set(lengths)
        delta["chains"] = []
        for chain in plan["chains"]:
            path = chain["parts"]
            if lengths.keys() & set(path):
                if not chain.get("lengths"):
                    raise ValueError("原链没有明确节长，须提交完整 chains")
                unresolved.difference_update(path)
                chain = {
                    **chain,
                    "lengths": [
                        lengths.get(k, v) for k, v in zip(path, chain["lengths"], strict=True)
                    ],
                }
            delta["chains"].append(chain)
        if unresolved:
            raise ValueError(f"只有链内节段可调整 length，检查 {sorted(unresolved)}")
    edit = DesignEdit.model_validate(delta)
    # 若设计师主动缩小包络却遗漏改节长，不能在下一轮把尺寸再撑回旧值。
    # 轴长与世界包络不同，返回明确的上界，请设计师决定改哪一项。
    previous = {
        key: v
        for c in plan.get("chains", [])
        if c.get("lengths")
        for key, v in zip(c["parts"], c["lengths"], strict=True)
    }
    conflicts = []
    for form in edit.forms:
        key = form.id
        if key in lengths or key not in previous or form.size == forms[key].size:
            continue
        norm = hypot(*form.axis)
        upper = min(
            s * norm / abs(a)
            for s, a in zip(form.size, form.axis, strict=True)
            if abs(a) > norm * 1e-8
        )
        if previous[key] > upper * (1 + 1e-8):
            conflicts.append(f"{key} 旧长 {previous[key]:g}，新上界 {upper:.6g}")
    if conflicts:
        raise ValueError(
            "包络缩小但未改轴长。每个受影响的 adjust.ID 必须加 length 数值或扩大 size，单改文字无效。"
            + "、".join(conflicts)
        )
    return edit


def repair_plan(
    task: CreativeSession,
    stage: str,
    plan: Record,
    targets: Structure,
    context: Record,
    seen: set[str],
    *,
    attempts: int,
    lineage: list[Record] | None = None,
) -> tuple[Record, Structure]:
    """修订及身份审计共同提交。校验回调可以反复试算，失败或重复的候选不影响可信历史。"""

    def apply(raw: Record) -> tuple[Record, Structure, list[Record]]:
        trial = list(lineage or [])
        updated = apply_design_edit(plan, targets, local_edit(plan, targets, raw), lineage=trial)
        if design_signature(*updated) in seen:
            raise ValueError("结构与已拒稿重复，请修改实际可执行的尺寸、形态或装配关系")
        return *updated, trial

    def check(raw: Record) -> None:
        apply(raw)

    constraints: Record = {}
    if lineage:
        constraints["已冻结身份映射，不要作为本轮增量返回"] = [
            {k: row[k] for k in ("source", "kind", "parts", "root")} for row in lineage
        ]
    complex_design = (
        plan.get("chains") or targets.branches or any(m.get("insertPose") for m in plan["members"])
    )
    if targets.branches:
        constraints["分叉修订协议"] = (
            "仅改尺寸时只返回 adjust 与 proportions。不要填 forms 或 members。"
            "用 adjust.ID.shape 同步零件文字，以实算尺寸替换旧注释。"
            "修订明确的数值冲突时可复用候选尺寸，勿改变已合格比例。"
            "共根枝从 start 出发，若指定额外接点，末端 end 留给远端连接。"
        )
    if plan.get("chains"):
        constraints["可单改轴长的实体ID"] = {
            key: v
            for c in plan["chains"]
            if c.get("lengths")
            for key, v in zip(c["parts"], c["lengths"], strict=True)
        }
        constraints["局部改链"] = (
            "只按单节实体 ID 写 adjust，禁用整体角色名。需要改链总长时，在各节 adjust 内写 length 新轴长，程序重算总长。改 size 不会改变轴长。"
        )
    result = task.ask(
        stage,
        _FIX + (_LOCAL_FIX if complex_design else ""),
        {**context, **constraints, "待修清单": plan, "待修结构": targets.model_dump()},
        check,
        attempts=attempts,
    )
    revised, shape, audit = apply(result)
    if lineage is not None:
        lineage.extend(audit[len(lineage) :])
    return revised, shape
