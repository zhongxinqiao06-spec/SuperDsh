"""网格生成前对方案做可重复的局部检查，保留文字中有明确计数的结构要求。"""

import re
from math import hypot

from toolkits.studio_chat.craft_form_rules import form_issues
from toolkits.studio_chat.craft_relation_rules import relation_issues
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.craft_topology import topology_issues
from toolkits.studio_chat.creative_session import Record

_NUMBERS = {
    "两": 2,
    "双": 2,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_NUMBER = r"(?<![0-9零一二三四五六七八九十百两双])([双两二三四五六七八九]|[1-9][0-9]?)"
_FORK = re.compile(
    r"(?:分叉|分岔|分出|分为|岔出|分成|(?<![部区细均等积百])分)(?:左右|上下|两侧|对称)?"
    + _NUMBER
    + r"(?:个|条|片|根)?(?:枝|支臂|臂|叶|叉|杈|分支|岔|瓣|支(?!撑|架|柱|点))|"
    + _NUMBER
    + r"叉(?:腿|臂|枝|结构|端)"
)
_SUPPORT = re.compile(
    r"由"
    + _NUMBER
    + r"(?:个|条|根|只|组|座|枚|块|片)[^，。；、,.;\n]{0,10}?(?:共同|直接)?(?:支撑|承托|承重|托起)"
)
_PAIRED_FORK = re.compile(
    r"(?:分叉|分岔|分枝|分出|岔开)[^。；]{0,24}?(?:左右|上下|两侧)各(?:一|1)(?:个|条|片|根)?(?:枝|支臂|臂|叶|叉|杈|瓣|支(?!撑|点|架))"
)
_NEGATIVE = re.compile(
    r"(?:禁止|取消|不要|不[需含带应能必设用]|不使用|不是|无需|无须|没有|避免|去掉|移除)[^，。；、,.;\n]{0,6}$|(?:非|无|不|未|勿|禁止|取消|避免|去掉|移除|没有|不需要|不要|不是|不使用|无需|不必)(?:再|有|使用|采用|添加|设计|形成|呈现|出现|带有|设置|水平|垂直|必须|明显|任何|的|是|会|能|直接|共同)*$"
)


def commitments(brief: str, plan: Record) -> list[Record]:
    """只提取带明确数量的直接表述。无形态信息的省略、否定与普通形容词不据此补造实物。"""
    result: list[Record] = []
    sources = [("", brief), ("", plan.get("proportions", ""))]
    sources.extend((m["id"], m["shape"]) for m in plan["members"])
    for key, text in sources:
        for pattern, mode in ((_FORK, "fork"), (_PAIRED_FORK, "fork"), (_SUPPORT, "support")):
            for match in pattern.finditer(text):
                if _NEGATIVE.search(text[: match.start()]):
                    continue
                if mode == "support" and _NEGATIVE.search(match.group()[:-2]):
                    continue
                word = "2" if pattern is _PAIRED_FORK else next(g for g in match.groups() if g)
                n = int(word) if word.isdecimal() else _NUMBERS[word]
                if not 2 <= n <= 32:
                    continue
                row = {"kind": mode, "id": key, "count": n, "evidence": match.group()}
                if not any((t["id"], t["kind"], t["count"]) == (key, mode, n) for t in result):
                    result.append(row)
    # 同一句总述不能和已经定位到具体件的声明重复计票。
    return [
        r
        for r in result
        if r["id"]
        or not any(t["id"] and t["kind"] == r["kind"] and t["count"] == r["count"] for t in result)
    ]


def plan_issues(plan: Record, targets: Structure, claims: list[Record]) -> list[Record]:
    """不依赖审稿模型的装配约束、包络和明确数量检查。通过本函数并不意味着语义完整。"""
    targets.bind(plan)
    result = form_issues(plan, targets) + relation_issues(plan, targets)
    result.extend(branch_issues(plan, targets))
    if plan.get("chains"):
        from toolkits.studio_chat.craft_articulation import chain_evidence

        result.extend(chain_evidence(plan, targets)["issues"])
    if any(m.get("joint") == "insert" for m in plan["members"]):
        from toolkits.studio_chat.craft_insert import insert_evidence

        result.extend(insert_evidence(plan, targets)["issues"])
    if any(m.get("continuous") for m in plan["members"]):
        result.extend(topology_issues(plan, targets.model_dump()))
    counts = {m["id"]: m.get("count") or 1 for m in plan["members"]}
    for claim in claims:
        key, n = claim["id"], claim["count"]
        if claim["kind"] == "fork":
            mode = "共根分叉"
            represented = any(
                b.count == n and counts[b.root] == 1 and (not key or key in {b.root, *b.arms})
                for b in targets.branches
            )
        else:
            mode = "直接承托"
            represented = any(
                sum(counts[k] for k in b.bases) == n and (not key or key in {b.load, *b.bases})
                for b in targets.supports
            )
        if not represented:
            result.append(
                {
                    "code": "missing_" + claim["kind"],
                    "id": key or "subject",
                    "reason": f"“{claim['evidence']}”要求{n}件{mode}，尚无对应实例和显式关系",
                }
            )
    return result


def branch_issues(plan: Record, targets: Structure) -> list[Record]:
    """在制网前区分分枝本体与挂在枝端的圆球等无方向端件。保留模型的原始设计，退回有矛盾的分叉。"""
    forms = {f.id: f for f in targets.forms}
    members = {m["id"]: m for m in plan["members"]}
    faults = []
    for branch in targets.branches:
        if not branch.sharedRoot:
            continue
        for key in branch.arms:
            arm = members[key]
            parent = branch.root
            direct = arm.get("joint") == "touch" and arm.get("parent") == parent
            if not direct and not any(
                not j.get("via") and {j["parent"], j["child"]} == {parent, key}
                for j in plan.get("joints", [])
            ):
                faults.append(
                    dict(
                        id=key,
                        code="branch_contact",
                        reason=f"共根枝 {key} 缺少与 {parent} 的直接接点，末端附属物不得越级连接根",
                    )
                )
            f = forms.get(key)
            if (
                f is not None
                and max(f.size) <= min(f.size) * (1 + 1e-7)
                and all(abs(w**2 - 4 * t * (1 - t)) < 1e-7 for t, w in f.sections)
            ):
                faults.append(
                    dict(
                        id=key,
                        code="branch_terminal",
                        reason=f"{key} 为无方向等径球，不能替代从 {parent} 伸出的实体分枝。应单独列出有向枝段、将端件接在枝梢，保留端件身份。",
                    )
                )
    return faults


def project_lengths(
    plan: Record, targets: Structure, claims: list[Record]
) -> tuple[Structure, list[Record]]:
    """在固定节长和有向轴下，将包络尺寸投影到可容纳两端点的最近可行域，仍需独立审核。"""
    lengths: dict[str, set[float]] = {}
    for chain in plan.get("chains", []):
        if chain.get("lengths"):
            for key, length in zip(chain["parts"], chain["lengths"], strict=True):
                lengths.setdefault(key, set()).add(length)
    if not lengths:
        return targets, []
    proposal = targets.model_copy(deep=True)
    changes = []
    for form in proposal.forms:
        choices = lengths.get(form.id, set())
        if len(choices) != 1 or form.kind != "long" or form.cavity != "none":
            continue
        length = next(iter(choices))
        norm = hypot(*form.axis)
        size = [max(s, abs(a) / norm * length) for a, s in zip(form.axis, form.size, strict=True)]
        if max(size) > 5000 or all(
            a <= b * (1 + 1e-8) for a, b in zip(size, form.size, strict=True)
        ):
            continue
        changes.append(dict(id=form.id, before=form.size, after=size, length=length))
        form.size = size
    if not changes:
        return targets, []

    def failures(shape: Structure) -> set[tuple[str, str]]:
        return {(i["code"], i["id"]) for i in plan_issues(plan, shape, claims)}

    if not failures(proposal) < failures(targets):
        return targets, []
    return proposal, changes


def align_principal_axes(plan: Record, targets: Structure) -> tuple[Structure, list[Record]]:
    """为轴向件、可唯一识别厚度的实心薄片提出换轴。已可行的斜向设计保持原样。"""
    proposal = targets.model_copy(deep=True)
    changed = []
    issues = form_issues(plan, targets)
    locked = {k for path in plan.get("chains", []) for k in path["parts"]}
    locked.update(m["id"] for m in plan["members"] if m.get("insertPose"))
    sheets = {m["id"] for m in plan["members"] if m.get("profile") == "sheet"}
    for form in proposal.forms:
        sheet = form.kind == "normal" and form.id in sheets
        if (
            form.id in locked
            or form.cavity != "none"
            or (not sheet and sum(a != 0 for a in form.axis) != 1)
        ):
            continue
        if not any(
            row["id"] == form.id and row["code"] in {"long_axis", "normal_axis"} for row in issues
        ):
            continue
        choices = sorted(range(3), key=lambda i: form.size[i], reverse=form.kind == "long")
        first, second = choices[:2]
        a, b = form.size[first], form.size[second]
        if max(a, b) <= 1.5 * min(a, b):
            continue
        previous = form.axis
        form.axis = [0.0, 0.0, 0.0]
        sign = previous[first] if sheet and previous[first] else sum(previous)
        form.axis[first] = 1.0 if sign > 0 else -1.0
        if any(row["id"] == form.id for row in form_issues(plan, proposal)):
            form.axis = previous
            continue
        changed.append({"id": form.id, "before": previous, "after": form.axis})
    return proposal, changed
