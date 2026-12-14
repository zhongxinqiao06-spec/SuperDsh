"""几何制作前检查明确声明之间的矛盾。只按设计身份、约束和世界包络判断。"""

from collections import defaultdict
from collections.abc import Iterator
from itertools import combinations
from math import hypot, isclose

from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record

type _Pair = tuple[str, str]
type _Graph = dict[str, set[str]]


def _pair(a: str, b: str) -> _Pair:
    # 接触和间隙没有正反之分，承重方向、分枝所属和端头编号则不能交换。
    return (a, b) if a < b else (b, a)


def _cycles(edges: _Graph) -> Iterator[list[str]]:
    """只查同一类有方向的边，沿当前路径回到祖先才算闭环。共享支架形成的汇合不算。"""
    path: list[str] = []
    done: set[str] = set()
    reported: set[str] = set()

    def walk(key: str) -> Iterator[list[str]]:
        if key in done:
            return
        if key in path:
            cycle = path[path.index(key) :]
            if not reported.issuperset(cycle):
                reported.update(cycle)
                yield [*cycle, key]
            return
        path.append(key)
        for child in sorted(edges.get(key, ())):
            yield from walk(child)
        path.pop()
        done.add(key)

    for key in sorted(edges):
        yield from walk(key)


def _inside_issues(members: dict[str, Record], targets: Structure) -> Iterator[Record]:
    """推导单实例核心件在允许比例区间内仍然无法满足的包含关系。"""
    # forms 度量首个原型，不是多件组合的总跨度。消去所有零件共用的等比缩放后，
    # 取子件最小尺寸、父件最大尺寸，并在父件两侧各加实际验收允许的 0.5% 对角线。
    sizes = {
        f.id: f.size
        for f in targets.forms
        if members.get(f.id, {}).get("tier") == "core" and (members[f.id].get("count") or 1) == 1
    }
    for name, child in sizes.items():
        row = members[name]
        parent = row.get("parent")
        if row.get("joint") != "inside" or parent not in sizes:
            continue
        upper = [v * 1.5 for v in sizes[parent]]
        margin = 2 * 0.005 * hypot(*upper)
        impossible = []
        for axis, extent, limit in zip("XYZ", child, upper, strict=True):
            low, high = extent / 1.5, limit + margin
            if low > high and not isclose(low, high, rel_tol=1e-12):
                impossible.append(f"{axis} 轴最小 {low:.6g} 超过允许的 {high:.6g}")
        if impossible:
            detail = "，".join(impossible)
            yield dict(
                code="inside_size",
                id=name,
                reason=f"{name} 无法完全置于 {parent} 内，{detail}。请统一单位并校正两件的世界包络，若仅局部插接则修正 inside 关系。",
            )


def relation_issues(plan: Record, targets: Structure) -> list[Record]:
    """核对已通过 Blueprint 和 Structure.bind 的设计。只返回诊断，保留原始关系供复核。"""
    members = {m["id"]: m for m in plan["members"]}
    issues: list[Record] = list(_inside_issues(members, targets))
    contacts: dict[_Pair, set[str]] = defaultdict(set)
    endpoints: dict[_Pair, set[str]] = defaultdict(set)
    branches: _Graph = defaultdict(set)
    owners: _Graph = defaultdict(set)
    supports: _Graph = defaultdict(set)
    carried: _Graph = defaultdict(set)

    def note(code: str, key: str, reason: str) -> None:
        issues.append(dict(code=code, id=key, reason=reason))

    for key, item in members.items():
        if item.get("joint") == "touch":
            contacts[_pair(key, item["parent"])].add("装配贴合")
    for link in plan.get("joints", []):
        key, parent = link["child"], link["parent"]
        anchor = link.get("via") or parent
        end = link.get("end", "auto")
        contacts[_pair(key, anchor)].add(f"{key} 的 {end} 接点")
        if end in {"start", "end"}:
            endpoints[key, end].add(anchor)
        if anchor != parent:
            # 中间件仅产生两条毗邻的边，不能推导首尾必须互相贴合。
            contacts[_pair(anchor, parent)].add(f"{key} 经 {anchor} 的中间接点")
    for branch in targets.branches:
        for arm in branch.arms:
            branches[branch.root].add(arm)
            owners[arm].add(branch.root)
            contacts[_pair(branch.root, arm)].add("枝根贴合")
    for bearing in targets.supports:
        for base in bearing.bases:
            supports[bearing.load].add(base)
            carried[base].add(bearing.load)
            contacts[_pair(bearing.load, base)].add("下方直接承托")

    for key, item in members.items():
        if item.get("joint") != "clearance":
            continue
        parent = item["parent"]
        if evidence := contacts.get(_pair(key, parent)):
            note(
                "clearance_touch",
                key,
                f"{key} 与 {parent} 要求活动间隙，又声明了{'、'.join(sorted(evidence))}。请明确实际接触的零件，需留隙时把接点移至独立的连接件。",
            )
    for cycle in _cycles(supports):
        note(
            "support_cycle",
            cycle[0],
            f"受载件到下方支撑形成闭环 {' → '.join(cycle)}。请按实际高低调整承托方向或移除错误的承托关系。",
        )
    for cycle in _cycles(branches):
        note(
            "branch_cycle",
            cycle[0],
            f"从根到分枝形成闭环 {' → '.join(cycle)}。请保留从根向外的直接分枝，将回接改为普通接点。",
        )
    for arm, roots in owners.items():
        if len(roots) > 1:
            note(
                "branch_owner",
                arm,
                f"{arm} 被 {'、'.join(sorted(roots))} 同时列为直接分枝。请只指定一个枝根，跨根阵列按实际从属拆分设计 ID 并核对数量。",
            )
        both = endpoints.get((arm, "start"), set()) & endpoints.get((arm, "end"), set())
        if bound := roots & both:
            note(
                "branch_ends",
                arm,
                f"{arm} 的首尾都要求接入枝根 {'、'.join(sorted(bound))}，没有独立的展开端。请修正端号或将回环件移出分枝清单。",
            )

    # 仅核对明确命名的同一端。多实例缺少逐件分配信息，联接到同一节点的面也可共用端盖。
    repeated = {key for key, m in members.items() if (m.get("count") or 1) > 1}
    for (key, end), anchors in endpoints.items():
        if key in repeated:
            continue
        for a, b in combinations(sorted(anchors - repeated), 2):
            if _pair(a, b) in contacts or any(
                {a, b} <= graph.get(key, set()) for graph in (supports, carried, branches)
            ):
                continue
            note(
                "end_conflict",
                key,
                f"{key} 的 {end} 端同时指向独立锚点 {a} 和 {b}，未声明共同承托或接合。请分清首尾、明确共同接件或拆分实际构件。",
            )
            break
    return sorted(issues, key=lambda item: (item["code"], item["id"], item["reason"]))
