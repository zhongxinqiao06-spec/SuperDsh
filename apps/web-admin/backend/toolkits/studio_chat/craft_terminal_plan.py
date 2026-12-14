"""在制网之前识别双端接合误列的分枝。只提供待审候选，保留原始方向和所有接触。"""

import re
from collections.abc import Mapping
from copy import deepcopy

from toolkits.studio_chat.craft_expectations import Expectations
from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_plan_checks import commitments, plan_issues
from toolkits.studio_chat.craft_requirements import requirement_issues
from toolkits.studio_chat.craft_targets import Branch, Structure
from toolkits.studio_chat.creative_session import Record

# 没有数字但明确提到分叉的描述也不由本地规则改写。
_BRANCH = re.compile(r"分叉|分岔|分枝|分支|岔出|枝杈|共根|同根|\bfork\b|\bbranch(?:es)?\b", re.I)


def _evidence(branch: Branch, needs: Expectations) -> dict[str, list[str]] | None:
    """盲推必须独立给出端件→主杆→端件，或主杆接触两端。只接受无歧义的三件映射。"""
    core = {role.id: role for role in needs.roles}
    root = branch.root
    if (
        root not in core
        or core[root].count != 1
        or sum(r.count for r in core.values()) != 3
        or any(
            not r.core or r.cavity not in (None, "none") or _BRANCH.search(r.feature)
            for r in core.values()
        )
    ):
        return None
    tips = core.keys() - {root}
    if len(tips) == 1:
        pair = next(iter(tips))
        bindings = {root: [root], pair: branch.arms.copy()}
    elif tips == set(branch.arms):
        bindings = {key: [key] for key in core}
    else:
        return None

    covered: set[str] = set()
    for edge in needs.relations:
        if edge.kind == "touch":
            if edge.base == root:
                covered.update(edge.members)
            elif edge.members == [root]:
                covered.add(edge.base)
            else:
                return None
        elif edge.kind == "chain" and len(edge.members) == 2 and edge.members[0] == root:
            covered.update((edge.base, edge.members[1]))
        else:
            return None
    return bindings if covered == tips else None


def _eligible(plan: Record, targets: Structure, branch: Branch) -> bool:
    items = {r["id"]: r for r in plan["members"]}
    forms = {f.id: f for f in targets.forms}
    rod = items[branch.root]
    form = forms[branch.root]
    if (
        branch.sharedRoot
        or not branch.opposedAxis
        or len(items) != 3
        or len(forms) != 3
        or targets.supports
        or len(plan["joints"]) != 2
        or rod.get("profile") != "rod"
        or rod.get("parent") is not None
        or rod["joint"] != "free"
        or form.kind != "long"
        or form.cavity != "none"
    ):
        return False
    axis = "xyz".index(branch.opposedAxis)
    if any(v != 0 for i, v in enumerate(form.axis) if i != axis) or form.size[axis] < 2 * max(
        v for i, v in enumerate(form.size) if i != axis
    ):
        return False
    # 端号与有向分枝必须互相印证，负向主轴的局部起点在世界正侧。
    ends = ("start", "end") if form.axis[axis] > 0 else ("end", "start")
    actual = {
        j["child"]: j["end"]
        for j in plan["joints"]
        if j["parent"] == branch.root and not j.get("via")
    }
    if actual != dict(zip(branch.arms, ends, strict=True)):
        return False
    for key in branch.arms:
        tip = items[key]
        shape = forms[key]
        if (
            tip.get("profile") != "volume"
            or tip.get("parent") != branch.root
            or tip["joint"] != "touch"
            or shape.kind != "free"
            or shape.cavity != "none"
            or max(shape.size) > 1.1 * min(shape.size)
        ):
            return False
    return True


def propose_terminals(
    plan: Record, targets: Structure, claims: list[Record], needs: Expectations
) -> tuple[Record, Structure, list[Record]]:
    """为明确的双端安装提出端点归属修订，仍须按独立清单复审并测量两端实际接触。

    长轴杆的局部端点分别接触两件实心等轴体。只有错把端号写在无轴实体上的情形
    才交换接点方向。缺证、真实分叉或其他结构冲突均保留原方案，不签发造型许可。
    """
    unchanged: tuple[Record, Structure, list[Record]] = (plan, targets, [])
    if not isinstance(targets, Structure) or not isinstance(needs, Expectations):
        return unchanged
    try:
        if len(targets.branches) != 1:
            return unchanged
        # 在副本上重新绑定，杜绝被后续任务修改过的角色和方向绕过约束。
        checked = validated_plan(plan)
        shape = Structure.model_validate(targets.model_dump())
        shape.bind(checked)
        branch = shape.branches[0]
        if not _eligible(checked, shape, branch):
            return unchanged
        evidence = Expectations.model_validate(needs.model_dump())
        bindings = _evidence(branch, evidence)
        if (
            not bindings
            or not isinstance(claims, list)
            or any(row["kind"] == "fork" for row in [*claims, *commitments("", checked)])
        ):
            return unchanged
        text = [checked["proportions"], *(m["shape"] for m in checked["members"])]
        if any(_BRANCH.search(t) for t in text) or plan_issues(checked, shape, claims):
            return unchanged
        before = checked["joints"]
        after = [{**j, "child": j["parent"], "parent": j["child"]} for j in before]
        proposed = validated_plan({**checked, "joints": after})
        replacement = Structure(forms=shape.forms, branches=[], supports=[])
        if plan_issues(proposed, replacement, claims) or requirement_issues(
            proposed, replacement, evidence, bindings
        ):
            return unchanged
    except (KeyError, ValueError, TypeError, IndexError):
        return unchanged
    return (
        proposed,
        replacement,
        [
            {
                "root": branch.root,
                "axis": branch.opposedAxis,
                "negative": branch.arms[0],
                "positive": branch.arms[1],
                "removedBranch": branch.model_dump(),
                "before": before,
                "after": after,
            }
        ],
    )


def _direct_touches(needs: Expectations, bindings: Mapping[str, list[str]]) -> dict[str, set[str]]:
    # 不从角色名称或上一稿的数组顺序猜测端点身份。只信一对一的独立直接接触声明。
    single = {
        r.id: bindings[r.id][0]
        for r in needs.roles
        if r.count == 1 and r.core and len(bindings[r.id]) == 1
    }
    neighbors: dict[str, set[str]] = {}
    blocked: set[str] = set()
    for edge in needs.relations:
        keys = {edge.base, *edge.members}
        if edge.kind != "touch" or not keys <= single.keys():
            blocked.update(single[k] for k in keys if k in single)
            continue
        a = single[edge.base]
        for name in edge.members:
            b = single[name]
            neighbors.setdefault(a, set()).add(b)
            neighbors.setdefault(b, set()).add(a)
    return {k: v for k, v in neighbors.items() if k not in blocked}


def propose_joint_contact(
    plan: Record, targets: Structure, needs: Expectations, bindings: Mapping[str, list[str]]
) -> tuple[Record, list[Record]]:
    """为双端已接合的直杆纠正整件包含误标。仅替换 joint，不推断或修改实际嵌入深度。

    上轮绑定必须仍满足本稿的身份和独立结构要求。两个端面都须重新测量，候选仍需独立复审。
    """
    unchanged: tuple[Record, list[Record]] = (plan, [])
    if (
        not isinstance(needs, Expectations)
        or not isinstance(targets, Structure)
        or not isinstance(bindings, Mapping)
    ):
        return unchanged
    try:
        checked = validated_plan(plan)
        shape = Structure.model_validate(targets.model_dump())
        shape.bind(checked)
        evidence = Expectations.model_validate(needs.model_dump())
        if len(bindings) > 26 or any(
            not isinstance(v, list) or len(v) > 26 for v in bindings.values()
        ):
            return unchanged
        if requirement_issues(checked, shape, evidence, bindings):
            return unchanged
        neighbors = _direct_touches(evidence, bindings)
        forms = {f.id: f for f in shape.forms}
        protected = {k for b in shape.branches for k in (b.root, *b.arms)}
        protected.update(k for s in shape.supports for k in (s.load, *s.bases))
        changes: list[Record] = []
        for item in checked["members"]:
            key, parent = item["id"], item.get("parent")
            if (
                item["joint"] != "inside"
                or item.get("profile") != "rod"
                or key in protected
                or key not in neighbors
                or parent not in forms
                or key not in forms
            ):
                continue
            rod = forms[key]
            axes = [i for i, v in enumerate(rod.axis) if v]
            if len(axes) != 1 or rod.kind != "long" or rod.cavity != "none":
                continue
            axis = axes[0]
            length = rod.size[axis]
            span = forms[parent].size[axis]
            # 比较同一世界轴的全包络，局部塞入母件与整件可包含是两件事。
            if length <= span + 1e-8 or length <= max(
                v for i, v in enumerate(rod.size) if i != axis
            ):
                continue
            joints = [j for j in checked["joints"] if key in (j["child"], j.get("via"))]
            ends = {j["end"]: j["parent"] for j in joints if j["child"] == key and not j.get("via")}
            if (
                len(joints) != 2
                or set(ends) != {"start", "end"}
                or len(set(ends.values())) != 2
                or parent not in ends.values()
                or set(ends.values()) != neighbors[key]
            ):
                continue
            changes.append(
                dict(
                    id=key,
                    parent=parent,
                    before="inside",
                    after="touch",
                    ends=ends,
                    axis="xyz"[axis],
                    childSpan=length,
                    parentSpan=span,
                )
            )
        if not changes:
            return unchanged
        candidate = deepcopy(plan)
        edited = {row["id"] for row in changes}
        for member in candidate["members"]:
            if member["id"] in edited:
                member["joint"] = "touch"
        confirmed = validated_plan(candidate)
        if plan_issues(confirmed, shape, commitments("", confirmed)) or requirement_issues(
            confirmed, shape, evidence, bindings
        ):
            return unchanged
    except (KeyError, ValueError, TypeError, IndexError):
        return unchanged
    return candidate, changes
