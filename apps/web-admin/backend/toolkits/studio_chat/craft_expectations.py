"""与装配草案隔离的结构需求提取。只读用户题意和原始参考，不从候选反推目标。"""

import re
from math import log
from typing import Annotated, Literal, Self

import numpy as np
from pydantic import Field, model_validator

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_topology import FEATURE_GUIDE, Features, check_features
from toolkits.studio_chat.creative_session import CreativeSession

type RoleId = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,35}$")]
type Dimension = Literal["x", "y", "z", "max", "min", "length"]
type _Bound = Annotated[float, Field(gt=0, le=1e6)]


class Role(Contract):
    """按独立实体描述必需的功能角色，同一个实例不能同时冒充两个角色。"""

    id: RoleId
    feature: str = Field(min_length=1, max_length=180)
    count: int = Field(ge=1, le=32)
    core: bool
    segments: int | None = Field(default=None, ge=2, le=8, exclude_if=lambda v: v is None)
    cavity: Literal["none", "through", "bowl", "open"] | None = None
    features: Features = Field(default_factory=list, exclude_if=lambda v: not v)
    parts: list[RoleId] = Field(default_factory=list, max_length=8, exclude_if=lambda x: not x)

    @model_validator(mode="before")
    @classmethod
    def ordered_parts(cls, raw: object) -> object:
        """优先让设计者直接命名各节。段数由程序得出，若同时给出两个相互矛盾的数字则拒绝。"""
        if not isinstance(raw, dict):
            return raw
        if isinstance(raw.get("segments"), list):
            if "parts" in raw:
                raise ValueError("只写一份 parts 有序节段表")
            raw = {**raw, "parts": raw["segments"], "segments": len(raw["segments"])}
        if isinstance(raw.get("parts"), list) and raw["parts"] and "segments" not in raw:
            return {**raw, "segments": len(raw["parts"])}
        return raw


class Relation(Contract):
    """fork 和 support 需要显式几何约束，chain 需要从根到梢的逐个接点。"""

    kind: Literal["touch", "inside", "insert", "clearance", "fork", "support", "chain"]
    base: RoleId
    members: list[RoleId] = Field(min_length=1, max_length=18)
    sharedRoot: bool = Field(default=False, exclude_if=lambda v: not v)

    @model_validator(mode="before")
    @classmethod
    def directed_support(cls, raw: object) -> object:
        """让设计者明确指名受载件和下方承托者。已有 base/members 记录按原方向读取。"""
        if (
            isinstance(raw, dict)
            and raw.get("kind") == "support"
            and ("load" in raw or "bases" in raw)
        ):
            if set(raw) != {"kind", "load", "bases"}:
                raise ValueError("承托关系要明确写 load、bases，不可混用端点")
            return {"kind": "support", "base": raw["load"], "members": raw["bases"]}
        return raw


class Ratio(Contract):
    """摆好姿态后的世界包络比值，多个实例按单件约束。"""

    left: RoleId
    dim: Dimension
    right: RoleId
    ref: Dimension
    low: _Bound
    high: _Bound


class Expectations(Contract):
    """独立设计依据。先排除不存在的引用、矛盾的比例区间和漏计的枝数。"""

    roles: list[Role] = Field(min_length=1, max_length=26)
    relations: list[Relation] = Field(max_length=32)
    ratios: list[Ratio] = Field(min_length=1, max_length=24)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        """双向不等式在对数域转为差分约束，负环表示不存在同时可行的比例。"""
        roles = {r.id: r for r in self.roles}
        core = {k for k, r in roles.items() if r.core}
        if len(roles) != len(self.roles) or not 1 <= len(core) <= 18:
            raise ValueError("角色ID须唯一，核心角色1至18个")
        occupied = set(roles)
        if sum((r.segments or 1) for r in self.roles if r.core) > 18:
            raise ValueError("核心节段与单件原型合计不能超过18。将次要附件独立标为非核心")
        for role in self.roles:
            check_features(role.feature, role.features)
            if role.parts:
                if (
                    len(role.parts) != role.segments
                    or len(set(role.parts)) != len(role.parts)
                    or occupied.intersection(role.parts)
                ):
                    raise ValueError(
                        f"{role.id} 的近端到远端节段数与声明不符、命名重复或被其他角色占用"
                    )
                occupied.update(role.parts)
            if role.segments and (
                not role.core or role.count != 1 or role.cavity not in (None, "none")
            ):
                raise ValueError("链式角色须为单条核心实心链，成对的链分别命名")
            if not role.feature.strip() or (role.cavity is not None and not role.core):
                raise ValueError("角色要有实际结构描述，仅对核心角色声明空腔类型")
        # 同一条链有两种书写粒度。只折叠完整顺序或已知首尾的直接接点，绝不吞掉中间挂点。
        if any(r.parts for r in self.roles):
            self.relations = self._role_edges()
        groups = set()
        for edge in self.relations:
            if edge.sharedRoot and edge.kind != "fork":
                raise ValueError("仅共根分叉可以声明 sharedRoot")
            group = {edge.base, *edge.members}
            if len(group) != len(edge.members) + 1 or group - roles.keys():
                raise ValueError("关系含重复、自引用或未知角色")
            if edge.kind in {"fork", "support"}:
                if (edge.kind, edge.base) in groups:
                    raise ValueError("同一个根的分叉或承托请合并声明")
                groups.add((edge.kind, edge.base))
            if edge.kind in {"fork", "chain"} and sum(roles[k].count for k in edge.members) < 2:
                raise ValueError(
                    f"{edge.base} 下游只有单件 {edge.members}。只有两个直接相接实体时用 touch，不得以 chain 或 fork 表达。串联按实际顺序至少三个实体。"
                )
            if edge.kind in {"fork", "chain"} and roles[edge.base].count != 1:
                raise ValueError("每组分叉或串联需要一个可独立绑定的根，不能借用阵列总数")
        edges = []
        for k in core:
            for dim in ("x", "y", "z"):
                edges.extend([((k, "max"), (k, dim), 0.0), ((k, dim), (k, "min"), 0.0)])
        for r in self.ratios:
            a, b = (r.left, r.dim), (r.right, r.ref)
            if {r.left, r.right} - core or a == b or r.low > r.high:
                raise ValueError("比例只比较核心角色的两个不同尺寸，区间不能倒置")
            for key, dim in (a, b):
                if bool(roles[key].segments) != (dim == "length"):
                    required = (
                        "只允许 length"
                        if roles[key].segments
                        else "只允许 x、y、z、min、max，单根件最长尺寸用 max，禁用 length"
                    )
                    raise ValueError(
                        f"{key} 的量纲冲突，当前用了 {dim}，{required}。不要把整体和它的各个分支合成一条链。共根结构按根→各独立枝段→各梢端附件分层，fork.members 只列中间的枝段，附件用 touch 或 support 单独接在对应枝段上。"
                    )
            edges.extend([(b, a, log(r.high)), (a, b, -log(r.low))])
        # 链的累计长度是独立的量，不能和折叠后的世界包络直接互换。
        ids = {
            (k, dim): i * 6 + j
            for i, k in enumerate(sorted(core))
            for j, dim in enumerate(("x", "y", "z", "min", "max", "length"))
        }
        dist = np.full((len(ids), len(ids)), np.inf)
        np.fill_diagonal(dist, 0.0)
        for start, end, weight in edges:
            a_id, b_id = ids[start], ids[end]
            dist[a_id, b_id] = min(dist[a_id, b_id], weight)
        for i in range(len(ids)):
            np.minimum(dist, dist[:, i, None] + dist[None, i, :], out=dist)
            if dist.diagonal().min() < -1e-10:
                # 重新计算去掉一条规则后的可行区间，仅提供矛盾证据，不替审核者放宽尺寸。
                for index, rule in enumerate(self.ratios):
                    rest = np.full_like(dist, np.inf)
                    np.fill_diagonal(rest, 0.0)
                    offset = len(edges) - 2 * (len(self.ratios) - index)
                    for src, dst, cost in edges[:offset] + edges[offset + 2 :]:
                        a_idx, b_idx = ids[src], ids[dst]
                        rest[a_idx, b_idx] = min(rest[a_idx, b_idx], cost)
                    for pivot in range(len(ids)):
                        np.minimum(rest, rest[:, pivot, None] + rest[None, pivot, :], out=rest)
                        if rest.diagonal().min() < -1e-10:
                            break
                    else:
                        x, y = ids[rule.left, rule.dim], ids[rule.right, rule.ref]
                        lo, hi = np.exp(-rest[x, y]), np.exp(rest[y, x])
                        raise ValueError(
                            f"尺寸比例之间存在不可同时满足的约束。ratios[{index}] 的 {rule.left}.{rule.dim}/{rule.right}.{rule.ref} 指定 {rule.low:g}~{rule.high:g}，其余比例推出 {lo:.5g}~{hi:.5g}，区间不相交。核对方向，删除无依据的冗余推测，仍须保留一个有依据的比例。"
                        )
                raise ValueError("尺寸比例之间存在多组不可同时满足的约束，请重新推导区间")
        for k in core:
            dims = [ids[k, d] for d in ("x", "y", "z")]
            if max(dist[ids[k, "max"], dims]) < -1e-10 or max(dist[dims, ids[k, "min"]]) < -1e-10:
                raise ValueError(f"{k} 的最长或最短边无法对应任一实际尺寸")
        return self

    def _role_edges(self) -> list[Relation]:
        starts = {r.parts[0]: r.id for r in self.roles if r.parts}
        ends = {r.parts[-1]: r.id for r in self.roles if r.parts}
        paths = {tuple(r.parts): r.id for r in self.roles if r.parts}
        owners = {k: r.id for r in self.roles for k in r.parts}
        result = []
        for edge in self.relations:
            if edge.kind == "chain" and edge.base in starts and not edge.sharedRoot:
                path = [edge.base, *edge.members]
                match = next((p for p in paths if tuple(path[: len(p)]) == p), None)
                if match is not None:
                    rest = path[len(match) :]
                    if not rest:
                        continue
                    edge = Relation(
                        kind="touch" if len(rest) == 1 else "chain", base=paths[match], members=rest
                    )
            if edge.kind == "touch" and not edge.sharedRoot:
                edge = Relation(
                    kind="touch",
                    base=ends.get(edge.base, edge.base),
                    members=[starts.get(k, k) for k in edge.members],
                )
            for key in [edge.base, *edge.members]:
                if key in owners:
                    raise ValueError(
                        f"{key} 是 {owners[key]} 的内部节段。跨角色关系要使用角色名，链内部连接由 parts 声明；挂在中间节点的独立实物应拆为可独立绑定的角色。"
                    )
            result.append(edge)
        return result


_EXTRACT = (
    FEATURE_GUIDE
    + """
在布景前独立识别第一主角的实体结构。从题意和参考图（如有）主动补齐不可缺的部位与明确的随附物。场地、远近景、字样、光效、花纹、负空间不属装配。只返回 JSON
{"roles":[{"id":"英文短ID","feature":"实体功能和组成","count":1,"core":true}],"relations":[],"ratios":[{"left":"核心角色ID","dim":"x","right":"核心角色ID","ref":"y","low":正数下限,"high":正数上限}]}。
roles 共1至26项，核心1至18个件。核心有独立可测量几何，其余为 false。三轴均可量的连续主身只列一个角色。容器底、肩、颈、内外壁及唇缘整体列一个 cavity=open 的核心。容器里的独立插入物及其端部件也要列明。其他 cavity 可为 through、bowl 或 none，不确定则省略。
count 是实际件数。姿态、方向或挂点不同的相对两侧实物分别取名。成对叶片或两个末端不能合计为1件。相同原型可用 count 重复1至32次。贴身表面的颜色变化、图案、粒子只写 features，不能挤占实体角色。
仅对有活动关节的多节长构件，单条链写成一个核心角色，count=1，额外加 parts 数组列从近到远2~8个英文节段ID。每个 ID 全局唯一。不要输出 segments。各肢链分别挂在主身上；主身不能包含四肢。末端团块、手足或工具分列，挂在相应链的远端。普通连续杆、弯曲枝、插入物和单体不写 parts，弯曲不等于存在关节。
relations 每项 {kind,base,members}，base 为已声明的单个角色ID，members 为其余角色ID数组。不重复、不自指。
- touch 表示直接接触，若接到一条链，作为 members 从近端接入，作为 base 从远端接出。三件以上依次串联用 chain，所有角色 count=1。不得跳过中间层。
- 多枝真正共用同一节点用 fork，明确加 sharedRoot:true，根唯一、各枝按方向逐一列角色，至少两枝。不同挂点、对称附件、杆两端各接一物属普通 touch。
- 插入开口用 insert，base 为容器，members 为部分穿入的独立件。inside 表示整体包含，clearance 表示留净空。
- 仅有真实自下向上的直接承重才用 {kind:"support",load:受载角色,bases:[下方承托角色]}，同一受载件只列一次。悬浮、肢体和附着不能算承重。
ratios 只给最有依据的1至3项。两个角色均须 core=true，parts 成员不是角色。链角色只用 length 表示逐段轴长之和。普通角色只用 x、y、z、max、min 表示单个实例姿态下的宽、高、深、最长边、最短边。low ≤ left.dim 除以 right.ref ≤ high。不要把位置高度、离地高度、整体跨度当作单件尺寸，优先用同一主件两个稳定方向的比例。没有明确依据时勿臆造跨件比值。没有实体连接可以空 relations。
"""
)


def infer_expectations(task: CreativeSession, *, attempts: int = 2) -> Expectations:
    """独立请求不带分镜、候选、已有零件名或评审意见。只返回可验证要求。"""

    def check(raw: dict[str, object]) -> None:
        # 把错误精确定位到盲推稿自己的尺寸引用，不向独立任务泄漏候选装配。
        roles = raw.get("roles")
        ratios = raw.get("ratios")
        if isinstance(roles, list) and len(roles) <= 26 and isinstance(ratios, list):
            core = [
                str(r.get("id", ""))[:36]
                for r in roles
                if isinstance(r, dict) and r.get("core") is True
            ]
            for i, row in enumerate(ratios[:24]):
                if not isinstance(row, dict) or not core:
                    break
                left, right = row.get("left"), row.get("right")
                a, b = row.get("dim"), row.get("ref")
                axes = ("x", "y", "z", "min", "max", "length")
                if (
                    left not in core
                    or right not in core
                    or a not in axes
                    or b not in axes
                    or (left, a) == (right, b)
                ):
                    raise ValueError(
                        f"ratios[{i}] 的尺寸引用不合法。若角色仅描述光、点阵、贴图，请并入所属实体的 features，删除该虚构角色及相应关系。dim 是分子方向，ref 是分母方向，"
                        '普通件只用 "x"、"y"、"z"、"max"、"min"，多节角色只用 "length"。'
                        "分子分母不可为同一尺寸。每一项的 left 和 right 只可取核心 ID " + str(core)
                    )
        checked = Expectations.model_validate(raw)
        for role in checked.roles:
            if (
                role.count == 1
                and not role.segments
                and re.search(
                    r"(?:分叉|分岔|分出|分成|共根).{0,18}(?:左右|对称|相对)?(?:两|二|双|2)(?:枝|臂|片|叶|瓣|叉)",
                    role.feature,
                )
                and not re.search(
                    r"(?:没有|无需|非|不|无)(?:分叉|分岔|分出|分成|共根)", role.feature
                )
            ):
                raise ValueError(
                    f"{role.id} 将分叉的多个独立末端合为单件。请核对真实构造，若确有分枝请分列独立角色、直接指向根的 fork 和 sharedRoot；普通连续区域须说明没有分叉。"
                )

    # 不向盲推泄漏任何候选的名称、件数、位置或方案。仅提醒投影不可当作装配证据。
    focus = (
        "只拆解参考图的第一主角自身。场地、背景和投影上与其重叠的景物不属于这次装配。独立伸出或分叉的实体要逐一列角色，不能把整件作品当作一个不可分的角色。"
        if task.reference
        else ""
    )
    raw = task.ask("structure-brief", _EXTRACT + focus, {}, check, attempts=attempts)
    return Expectations.model_validate(raw)
