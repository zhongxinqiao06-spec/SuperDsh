"""造型前独立提取、几何推理、语义对照与有界修订。任何缺失的证据都不能被默认通过。"""

from dataclasses import dataclass
from itertools import pairwise
from math import dist
from typing import Annotated, Self

from pydantic import Field, model_validator

from toolkits.studio_chat.craft_articulation import chain_evidence
from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_dimension_evidence import dimension_evidence
from toolkits.studio_chat.craft_expectations import Expectations, RoleId, infer_expectations
from toolkits.studio_chat.craft_insert import insert_evidence, project_tilts
from toolkits.studio_chat.craft_lineage import validate_lineage
from toolkits.studio_chat.craft_mounts import axial_layout, normalize_supports
from toolkits.studio_chat.craft_plan_checks import (
    align_principal_axes,
    commitments,
    plan_issues,
    project_lengths,
)
from toolkits.studio_chat.craft_plan_forks import propose_forks
from toolkits.studio_chat.craft_plan_repair import design_signature, repair_plan
from toolkits.studio_chat.craft_ratio_solver import project_ratios
from toolkits.studio_chat.craft_requirements import requirement_issues
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.craft_terminal_plan import propose_joint_contact, propose_terminals
from toolkits.studio_chat.craft_topology import topology_map
from toolkits.studio_chat.craft_topology_repair import (
    follow_split,
    propose_end_fit,
    synchronize_fit,
)
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.workspace import encode, sha

type _Note = Annotated[str, Field(min_length=2, max_length=240, pattern=r"\S")]
_REVIEW_LIMIT = 3
# 始终保留造型和三视复审各一次。修订至少还需一次独立复核。
_RESERVE = 2


class Checks(Contract):
    """每类给出可核实的设计依据；不适用时说明原因。"""

    anatomy: _Note
    proportions: _Note
    branches: _Note
    support: _Note
    openings: _Note
    surface: _Note | None = Field(default=None, exclude_if=lambda v: v is None)
    alignment: _Note | None = Field(default=None, exclude_if=lambda v: v is None)


class DesignReview(Contract):
    """复核者仅负责独立辨认和提出异议，最终结论同时受可执行检查约束。"""

    bindings: dict[RoleId, list[RoleId]]
    checks: Checks
    defects: list[_Note] = Field(max_length=16)
    passed: bool

    @model_validator(mode="after")
    def complete(self) -> Self:
        if self.passed == bool(self.defects):
            raise ValueError("拒绝须给出具体缺陷，有缺陷时不得通过")
        return self

    def bind(self, needs: Expectations, plan: Record) -> None:
        """审核连线只能引用当前稿件，缺件应明确填空列表。"""
        names = {r.id for r in needs.roles}
        if set(self.bindings) != names:
            raise ValueError("bindings 必须且仅包含全部角色 " + str(sorted(names)))
        ids = {m["id"] for m in plan["members"]}
        for group in self.bindings.values():
            if len(group) != len(set(group)) or set(group) - ids:
                raise ValueError("角色映射须填合法零件 ID，缺失写空数组，不能编造或重复 ID")


_REVIEW = """
先独立辨认结构与漏件，再验证已有证据。roles 和 members 属于两个命名空间，由 bindings 对应，名称不同不构成缺陷。segments=N 的一个角色对应 chains.parts 中顺序完全相同的 N 个核心 ID，length 是各节轴长之和，与摆姿后的直线跨度不同。角色数量、实体数和节段数分别计数。由近端接上级、末段接附属件。
members 的 parent+joint 就是有效接点，joints 只补充指定端或额外接点，空数组不能单独判错。判定承托必须有重力方向的实际依据，不得要求为普通贴合、肢体或悬浮实体补 supports。insert 由 parent、insertPose 和后续容器网格共同执行，禁止在 joints 重复指定。审核插入意图和必要条件，厚底、内径、最终净空只能在制网后测量。不要以尚未生成网格、材质或未给出逐顶点坐标为理由拒绝方案。
先独立核对指代。features 是实体上的区域或表面表现，不占独立角色、不作支点。continuous 是同一连续体分段，共根分叉必须由真实不同分枝组成。区分杆件两端贴合与从一点长出的多个分枝。局部端面嵌合是 touch，inside 仅用于整件被包容。
核对有向比例时只算 left.dim ÷ right.ref，切勿用倒数比较。若复算采用的身份与本次判断一致，直接使用其结果，含等号边界；若指代错误，必须独立纠正绑定。装配语义、解剖和原题比例合理性另行审核，数值合格不能覆盖这些缺陷。只把实际阻塞项写入 defects。每条尽量在80字内。独立清单的 support 中 base 是上方 load，members 是下方 bases。附着不等于承重。insert 表示部分穿入 vessel 的开口，inside 表示整体包含。
独立审查三维主体的装配方案，此时还没有网格。以原始题意、参考（如有）及独立结构清单核对可执行字段。勿把零件描述或名称当成实施证据。
仅返回 JSON {bindings:{每个角色ID:[对应的实际装配ID]},checks:{anatomy:解剖或构造证据,proportions:宽厚与部件比例依据,branches:分叉和左右对应依据,support:承托和接合依据,openings:孔腔及内外依据},defects:[阻塞缺陷与修正方向],passed:布尔}。
角色不存在写 []，不得复用一个实体解释多个独立角色。相同角色多零件按实际顺序列出。逐一验算数量、单件尺寸、长轴与法向、轮廓走势、薄厚和孔道。审查两侧附件是否错挂一根、局部与整体是否重复、逐节结构是否都贴于同一端、接点是否有相互矛盾的占位。共根多叶须落实独立分支和分叉表，承托须落实支撑表，普通接触不能代替。镜像配对不可误判为分叉。只要题意要求，即使独立清单有遗漏也要指出。不适用时简述原因。每条描述2至240字符，最多16条缺陷。缺失、错误、不足以判断均拒绝，指出具体部位。
"""


def _facts(plan: Record, targets: Structure) -> Record:
    # 只提供可由本轮方案重算的数值和连接，不让旧意见影响独立审查。
    out: Record = {}
    if targets.branches:
        out["实际接点（子、父、约束）。touch 是有效曲面接合，具体贴点在空间求解阶段复测"] = [
            [m["id"], m["parent"], m["joint"]] for m in plan["members"] if m.get("parent")
        ]
        out["实际分叉表。sharedRoot 时母件与各枝共用节点，制网时检查接缝"] = [
            b.model_dump() for b in targets.branches
        ]
    if plan.get("chains"):
        evidence = chain_evidence(plan, targets)
        out["有向节段，近端为原点，totalLength为节长和，reach为首尾直距"] = evidence["chains"]
        out["节长核算"] = (
            "axisSpan=节长×各单位方向分量绝对值，slack=包络size减axisSpan。斜向时节长可大于任何单边；三项余量非负即容得下轴线。余量不代表截面厚度。截面与解剖仍须独立审查。"
        )
        if evidence["issues"]:
            out["未能展开的节段或角度尺寸冲突"] = evidence["issues"]
    if any(m.get("joint") == "insert" for m in plan["members"]):
        out["插入约束实算，pending 项待制网测量"] = insert_evidence(plan, targets)["inserts"]
        if any((m.get("insertPose") or {}).get("tilt") for m in plan["members"]):
            out["验收阶段分工"] = (
                "深度上界 depthUpperExclusive 是占外高的比例，requestedDepth 是绝对长度，不能直接比较。当前只判断姿态和装配是否有矛盾。随后将强制执行三角面开口和内壁净空检查，pending 不能单独作为拒绝依据。"
            )
    return out


def _pose_facts(plan: Record, pose: Record) -> Record:
    """用同一世界系量出关节间隙与末端升降。接点声明和骨架共点都不代替实体贴合复检。"""
    if not plan.get("chains"):
        return {}
    links = [[m["parent"], m["id"], m["joint"]] for m in plan["members"] if m.get("parent")]
    measured = []
    for chain in plan["chains"]:
        keys = chain["parts"]
        measured.append(
            dict(
                parts=keys,
                jointGaps=[
                    round(dist(pose[a]["end"], pose[b]["start"]), 4) for a, b in pairwise(keys)
                ],
                tipRise=round(pose[keys[-1]]["end"][1] - pose[keys[0]]["start"][1], 4),
            )
        )
    return {
        "已声明的接点[父件,子件,关系]，joints只列额外约束": links,
        "世界坐标实算，jointGaps为相邻端点间距，tipRise为末端相对根的上升量，负值向下。按原题核对动作，不按旧文字坐标推断": measured,
    }


def review_design(
    task: CreativeSession,
    index: int,
    plan: Record,
    targets: Structure,
    needs: Expectations,
    previous: dict[str, list[str]],
    *,
    pose: Record | None = None,
    shell: Record | None = None,
    preview: bytes | None = None,
    evidence: Record | None = None,
) -> DesignReview:
    """独立审核设计。若姿态改变，重审世界尺寸并保留已有角色和数量。"""

    def check(raw: Record) -> None:
        if isinstance(raw.get("checks"), dict) and (
            set(raw["checks"]) - set(Checks.model_fields)
            or not {"anatomy", "proportions", "branches", "support", "openings"}
            <= set(raw["checks"])
        ):
            raise ValueError(
                "checks 中只能有 anatomy、proportions、branches、support、openings 五个键。数量与角色归属写在 anatomy 中，其他异议填 defects。"
            )
        DesignReview.model_validate(raw).bind(needs, plan)

    # 不把检查器结论、前一轮意见或修订者自评带入新审稿。
    # 同名只能作为复算假设，角色是否正确仍由当前模型独立签认。
    known = {m["id"] for m in plan["members"]}
    assumed = {r.id: r.parts or [r.id] for r in needs.roles if not set(r.parts or [r.id]) - known}
    assumed.update({r: ids for r, ids in previous.items() if ids and set(ids) <= known})
    design = plan
    dimensions = dimension_evidence(plan, targets, needs, assumed)
    if evidence:
        # 装配草稿的像素中心不是三维坐标，避免把注释误作硬约束。实际挂点和局部站位单独提供。
        design = {
            **plan,
            "members": [{k: v for k, v in m.items() if k != "shape"} for m in plan["members"]],
        }
        design.pop("proportions", None)
        if dimensions["complete"]:
            evidence = {
                **evidence,
                "有向比例复算，边界包含等号，误差小于1e-8视为相等。独立复核绑定及题意": [
                    dict(
                        left=r["numerator"],
                        right=r["denominator"],
                        actual=[round(r[z]["value"], 9) for z in ("minimum", "maximum")],
                        required=[r["low"], r["high"]],
                        numericOK=r["ok"],
                    )
                    for r in dimensions["rows"]
                ],
            }
    raw = task.ask(
        f"structure-review-{index}" if pose is None else "rig-review",
        _REVIEW,
        {
            "独立清单": needs.model_dump(exclude_none=True),
            "装配": design,
            "结构": targets.model_dump(),
            **(
                {
                    "已编译粗模实测，单位为粗模世界坐标。共根首点必须重合，分叉在远端分离。touch 校验根环到母体表面，无须插孔。此时仅看造型，材质与环境稍后精修": evidence
                }
                if evidence
                else {}
            ),
            **(
                {
                    "仅按下列已解算的世界坐标判断实际姿态。shape里的坐标是早期画板注释，不同原点，不能跨坐标系相减。以下为实际粗模口沿的实测量，depth是占外高的比例，最终精度仍须制网复验": [
                        {
                            "container": row["id"],
                            "insert": item["id"],
                            "measured": item.get("observed"),
                            "floorGap": item["floorGap"],
                            "minLocalMargin": item["minLocalMargin"],
                        }
                        for row in shell["vessels"]
                        for item in row["inserts"]
                    ],
                    "依附接点[父, 子, 类型]，接触仍须三角面验证": [
                        [m["parent"], m["id"], m["joint"]]
                        for m in plan["members"]
                        if m.get("parent")
                    ],
                }
                if shell
                else {}
            ),
            **(
                {
                    "刚体重排后的端点及形体，以此处的世界坐标和姿态取代旧文字的画板位置。按原题和冻结比例审核": pose,
                    **_pose_facts(plan, pose),
                }
                if pose is not None
                else {}
            ),
            "bindings完整键集": [r.id for r in needs.roles],
            **_facts(plan, targets),
            "有向比例，身份假设须自行核实": "按实测表及独立清单核对。mounts.station 是从母件起点到接点的相对轴向位置，surfaceGaps 是实际间隙。"
            if evidence and dimensions["complete"]
            else dimensions["prompt"],
            **axial_layout(plan, targets),
        },
        check,
        images=(("曲面粗模", preview),) if preview else (),
        attempts=min(2, task.budget - task.calls - (_RESERVE if pose is None else 1)),
    )
    return DesignReview.model_validate(raw)


@dataclass(frozen=True)
class Preflight:
    """审批只绑定同一份设计，不允许在进入制网前换稿。"""

    plan: Record
    targets: Structure
    decision: Record

    def contract(self) -> Record:
        result = {"plan": self.plan, "structure": self.targets.model_dump()}
        if (
            not self.decision["passed"]
            or sha(encode(result)) != self.decision["contract"]
            or sha(encode(self.decision["measures"])) != self.decision["measureHash"]
            or self.decision["measures"].get("lineageHash")
            != (sha(encode(self.decision["lineage"])) if self.decision.get("lineage") else None)
        ):
            raise ValueError("结构方案未经批准或已被修改")
        return result


def propose_design(
    brief: str, plan: Record, targets: Structure, claims: list[Record]
) -> tuple[Record, Structure, Record]:
    """共用的无模型试算，只产生待审候选和对比证据，不签署造型许可。"""
    before = plan_issues(plan, targets, claims)
    tilted, tilts = project_tilts(plan, targets)
    if tilts:
        faults = plan_issues(plan, tilted, claims)
        if {(r["id"], r["code"]) for r in faults} < {(r["id"], r["code"]) for r in before}:
            targets = tilted
        else:
            tilts = []
    targets, extents = project_lengths(plan, targets, claims)
    targets, axes = align_principal_axes(plan, targets)
    plan, targets, forks = propose_forks(plan, targets, claims)
    merged = claims + [c for c in commitments(brief, plan) if c not in claims]
    return (
        plan,
        targets,
        {
            "before": before,
            "axisProposals": axes,
            **({"tiltProposals": tilts} if tilts else {}),
            **({"lengthProposals": extents} if extents else {}),
            "forkProposals": forks,
            "after": plan_issues(plan, targets, merged),
        },
    )


def preflight(
    task: CreativeSession,
    plan: Record,
    targets: Structure,
    *,
    independent: Expectations | None = None,
) -> Preflight:
    """同一宿主会话中独立取证，首审之外最多修订两次，模型传输和存储错误直接中止。"""
    task.require_output()
    targets.bind(plan)
    original = {"plan": plan, "structure": targets.model_dump()}
    task.save("structure-original", original)
    claims = commitments(task.brief, plan)
    ledger: list[Record] = []
    lineage: list[Record] = []
    seen: set[str] = set()
    needs_hash = ""

    def finish(reason: str, passed: bool = False) -> Preflight:
        decision: Record = {
            "passed": passed,
            "reason": reason,
            "calls": task.calls,
            "source": sha(encode(original)),
            "requirements": needs_hash,
            "contract": sha(encode({"plan": plan, "structure": targets.model_dump()}))
            if passed
            else None,
            "history": ledger,
            "lineage": lineage,
            "meshStarted": False,
            "environmentStarted": False,
        }
        if passed:
            # 分开保留原方案指纹及其独立量测依据。两者都由预检收据绑定，不接收造型者回填。
            measures: Record = {
                "bindings": ledger[-1]["review"]["bindings"],
                "ratios": [r.model_dump() for r in needs.ratios],
                "counts": {
                    m["id"]: m.get("count") or 1 for m in plan["members"] if m["tier"] == "core"
                },
            }
            if lineage:
                measures["lineageHash"] = sha(encode(lineage))
            if any(r.segments for r in needs.roles):
                measures["chains"] = {
                    r.id: measures["bindings"][r.id] for r in needs.roles if r.segments
                }
            decision.update(measures=measures, measureHash=sha(encode(measures)))
        task.save("structure-decision", decision)
        return Preflight(plan, targets, decision)

    if task.budget - task.calls < _RESERVE + (2 if independent is None else 1):
        return finish("预算不足以独立推理和审核，未生成网格")
    try:
        # 参考图同时涉及场景分层和比例闭包，允许再纠正一次格式或自相矛盾的区间。
        needs = (
            Expectations.model_validate(independent.model_dump())
            if independent is not None
            else infer_expectations(
                task,
                attempts=min(3 if task.reference else 2, task.budget - task.calls - _RESERVE - 1),
            )
        )
    except InvalidCandidate:
        return finish("未取得自洽的独立结构要求")
    evidence = {"expectations": needs.model_dump(exclude_none=True), "commitments": claims}
    needs_hash = sha(encode(evidence))
    task.save("structure-requirements", evidence)
    previous_bindings: dict[str, list[str]] = {}
    tracked: list[Record] = []
    for index in range(1, _REVIEW_LIMIT + 1):
        contacts: list[Record] = []
        if previous_bindings:
            plan, contacts = propose_joint_contact(plan, targets, needs, previous_bindings)
        plan, targets, terminals = propose_terminals(plan, targets, claims, needs)
        plan, normalized = normalize_supports(plan, targets)
        plan, targets, local = propose_design(task.brief, plan, targets, claims)
        if lineage:
            try:
                validate_lineage(plan, targets, lineage)
            except ValueError as error:
                return finish(f"自动提案改变已继承的实体或接点，停止制网。{str(error)[:140]}")
            local["lineage"] = lineage.copy()
        if normalized:
            local["supportContactProposals"] = normalized
        if terminals:
            local["terminalProposals"] = terminals
        if contacts:
            local["contactProposals"] = contacts
        current = {"plan": plan, "structure": targets.model_dump()}
        local["topology"] = topology_map(plan, current["structure"])
        if tracked:
            local["trackedSplits"] = tracked.copy()
        signature = design_signature(plan, targets)
        if signature in seen:
            return finish("修订后回到已拒绝的结构，停止重复审查")
        seen.add(signature)
        task.save(f"structure-candidate-{index}", current)
        row: Record = {
            "index": index,
            "contract": sha(encode(current)),
            "signature": signature,
            **local,
            "passed": False,
        }
        ledger.append(row)
        issues = list(local["after"])
        row["issues"] = issues
        try:
            vote = review_design(task, index, plan, targets, needs, previous_bindings)
        except InvalidCandidate:
            return finish("审核格式或角色映射无效，停止制网")
        row["review"] = vote.model_dump()
        previous_bindings = vote.bindings
        dimensions = dimension_evidence(plan, targets, needs, vote.bindings)
        row["dimensions"] = dimensions
        issues.extend(requirement_issues(plan, targets, needs, vote.bindings))
        for split in lineage:
            if (
                split.get("role")
                and vote.bindings[split["role"]] != split["parts"]
                and not (
                    split["kind"] == "fork"
                    and set(vote.bindings[split["role"]]) == set(split["parts"])
                )
            ):
                issues.append(
                    dict(
                        code="lineage_binding",
                        id=split["source"],
                        reason=f"原角色 {split['role']} 须完整绑定已继承的 {split['parts']}，串联件保持顺序",
                    )
                )
        for split in tracked:
            if set(vote.bindings[split["role"]]) != set(split["arms"]):
                issues.append(
                    dict(
                        code="split_identity",
                        id=split["role"],
                        reason="拆出的全部分枝必须对应原角色及冻结的两个新身份",
                    )
                )
        row["passed"] = vote.passed and not issues
        task.save(f"structure-verdict-{index}", row)
        if row["passed"]:
            return finish("结构预检通过", True)
        if index == _REVIEW_LIMIT:
            break
        room = task.budget - task.calls - _RESERVE - 1
        # 多件联立的纯尺寸问题优先在制网前求解。语义异议不能由数字消除，仍交模型修订。
        hints: Record = _facts(plan, targets)
        thin = {m["id"] for m in plan["members"] if m.get("profile") == "sheet"}
        wrong_normals = {i["id"] for i in issues if i["code"] == "normal_axis" and i["id"] in thin}
        if wrong_normals:
            hints[
                "以下薄片法向与包络冲突。逐个明确薄轴；若当前方向其实为伸展方向，请重新推导三维包络"
            ] = {
                f.id: dict(
                    shortest="xyz"[f.size.index(min(f.size))],
                    normalCandidate=[
                        (1 if a >= 0 else -1) if i == f.size.index(min(f.size)) else 0
                        for i, a in enumerate(f.axis)
                    ],
                )
                for f in targets.forms
                if f.id in wrong_normals and f.size.count(min(f.size)) == 1
            }
        if any(i["code"] == "relation_support" for i in issues):
            hints["独立审核确认的承托方向，需按真实接触复核"] = [
                {
                    "load": vote.bindings[r.base],
                    "bases": [k for x in r.members for k in vote.bindings[x]],
                }
                for r in needs.relations
                if r.kind == "support"
            ]
        layout = targets
        if (
            room >= 0
            and (len(targets.forms) > 1 or not vote.passed)
            and issues
            and all(r["code"] == "role_ratio" for r in issues)
        ):
            projected, edits = project_ratios(plan, targets, needs, vote.bindings)
            if edits and design_signature(plan, projected) not in seen:
                # 禁止直接留下数值描述与执行尺寸互相矛盾的方案。带数字的原文交原设计者同步。
                prose = [plan["proportions"], *(m["shape"] for m in plan["members"])]
                revision = not vote.passed or any(c.isdecimal() for s in prose for c in s)
                task.save(
                    f"structure-ratio-{index}", {"changes": edits, "requiresRevision": revision}
                )
                if not revision:
                    targets = projected
                    continue
                hints["满足比例的候选尺寸，仍须修正其他争议"] = edits
                layout = projected
        if room < 1:
            return finish("无法同时完成修订、独立复验和主体制作")
        if axial_layout(plan, layout):
            hints["双端尺寸执行方式"] = (
                "若是两端同轴接合，完整重写杆件的 members 项，加 endFit 字段使位置真正按尺寸求解。直柱接椭球选 seat（端缘嵌合），平端贴平面选 face。端件与直杆均须为单个 core，接点用 touch。采用复算的中心及间距并同步原描述，禁止为了修改中心改坏已正确的尺寸。"
            )
        before = plan
        inherited = len(lineage)
        try:
            plan, targets = repair_plan(
                task,
                f"structure-repair-{index}",
                plan,
                targets,
                {
                    "原始要求": evidence,
                    "角色对应": vote.bindings,
                    "实测约束冲突": issues,
                    "独立审查缺陷": vote.defects,
                    **hints,
                    "原稿有向比例复算": dimensions["prompt"],
                    **(
                        {
                            "候选尺寸复算": dimension_evidence(plan, layout, needs, vote.bindings)[
                                "prompt"
                            ]
                        }
                        if layout is not targets
                        else {}
                    ),
                    **axial_layout(plan, layout),
                },
                seen,
                attempts=min(2, room),
                lineage=lineage,
            )
        except InvalidCandidate as exc:
            fallback = propose_end_fit(plan, targets, needs, vote.bindings, exc.candidate)
            if not fallback or design_signature(fallback, targets) in seen:
                return finish("没有取得有效且不同的结构修订")
            if task.budget - task.calls < _RESERVE + 2:
                return finish("剩余预算不足以同步双端方案并重新独立审核")
            try:
                plan = synchronize_fit(task, f"structure-sync-{index}", fallback, targets)
            except InvalidCandidate:
                return finish("无法统一已求解的装配描述，停止制网")
            task.save(
                f"structure-fit-{index}",
                {"original": signature, "proposal": plan, "reviewRequired": True},
            )
        for item in lineage[inherited:]:
            previous = [name for name, ids in previous_bindings.items() if ids == [item["source"]]]
            if len(previous) == 1:
                item["role"] = previous[0]
                previous_bindings = {**previous_bindings, previous[0]: item["parts"].copy()}
            if item["kind"] == "fork":
                claims = [
                    {**c, "id": item["root"]}
                    if c["id"] == item["source"] and c["kind"] == "fork"
                    else c
                    for c in claims
                ]
        claims, needs, splits = follow_split(
            before, plan, targets, claims, needs, previous_bindings
        )
        if splits or len(lineage) > inherited:
            tracked.extend(splits)
            evidence = {
                "expectations": needs.model_dump(exclude_none=True),
                "commitments": claims,
                "trackedSplits": tracked.copy(),
                "lineage": lineage.copy(),
                "source": needs_hash,
            }
            needs_hash = sha(encode(evidence))
            task.save(f"structure-requirements-{index + 1}", evidence)
    return finish("结构修订后仍有阻塞缺陷，未生成网格")
