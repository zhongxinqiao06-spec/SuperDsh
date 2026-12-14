"""把盲推的功能角色逐项绑定到设计实体。核验展开数、直接关系和独立的比例区间。"""

from collections.abc import Mapping

from toolkits.studio_chat.craft_expectations import Dimension, Expectations, Ratio, Relation
from toolkits.studio_chat.craft_targets import FormTarget, Structure
from toolkits.studio_chat.creative_session import Record


def _linked(
    edge: Relation,
    base: list[str],
    parts: list[str],
    items: dict[str, Record],
    plan: Record,
    targets: Structure,
) -> bool:
    if edge.kind == "fork" and any((items[k].get("count") or 1) != 1 for k in base):
        return False
    if edge.kind == "fork":
        return len(base) == 1 and any(
            b.root == base[0]
            and set(parts) == set(b.arms)
            and (not edge.sharedRoot or b.sharedRoot)
            for b in targets.branches
        )
    if edge.kind == "support":
        return len(base) == 1 and any(
            b.load == base[0] and set(parts) == set(b.bases) for b in targets.supports
        )
    if edge.kind in ("inside", "clearance", "insert"):
        return all(items[k].get("joint") == edge.kind for k in parts) and {
            items[k].get("parent") for k in parts
        } == set(base)
    links: set[tuple[str, str]] = set()
    for row in items.values():
        if row.get("joint") == "touch":
            links.add((row["id"], row["parent"]))
    for joint in plan.get("joints", []):
        child, parent, via = joint["child"], joint["parent"], joint.get("via")
        if via:
            links.update([(child, via), (via, parent)])
        else:
            links.add((child, parent))

    def touches(a: str, b: str) -> bool:
        return (a, b) in links or (b, a) in links

    if edge.kind == "chain":
        # 相同原型全部挂在一个父件上不形成逐节相连的链。
        path = [*base, *parts]
        return (
            len(base) == 1
            and all((items[k].get("count") or 1) == 1 for k in path)
            and all(touches(a, b) for a, b in zip(path[:-1], path[1:], strict=True))
        )
    return all(any(touches(p, b) for b in base) for p in parts) and all(
        any(touches(p, b) for p in parts) for b in base
    )


def _length(size: list[float], dim: Dimension) -> float:
    if dim == "length":
        raise ValueError("关节链长度须逐节复算，不能以外包络替代")
    if dim == "max":
        return max(size)
    if dim == "min":
        return min(size)
    return size["xyz".index(dim)]


def role_lengths(
    plan: Record, targets: Structure, needs: Expectations, bindings: Mapping[str, list[str]]
) -> dict[str, float]:
    """一条链可以有多个核心实体，严格按近到远的实际顺序绑定。缺段或多算末端附属件均不提供读数。"""
    if not any(r.segments for r in needs.roles) or not plan.get("chains"):
        return {}
    from toolkits.studio_chat.craft_articulation import chain_evidence

    result: dict[str, float] = {}
    evidence = chain_evidence(plan, targets)
    for role in needs.roles:
        ids = bindings.get(role.id, [])
        if role.parts and ids != role.parts:
            continue
        if not role.segments or len(ids) != role.segments or len(set(ids)) != len(ids):
            continue
        rows = [r for r in evidence["chains"] if r["parts"] == ids]
        if len(rows) == 1 and rows[0]["totalLength"] > 0:
            result[role.id] = rows[0]["totalLength"]
    return result


def comparisons(
    rule: Ratio,
    forms: dict[str, FormTarget],
    bindings: Mapping[str, list[str]],
    lengths: dict[str, float],
) -> list[tuple[float, str, float, str, float]]:
    """审稿读数和约束判断复用同一组分子、分母与有序身份。"""

    def values(key: str, dim: Dimension) -> list[tuple[str, float]]:
        group = bindings[key]
        if dim == "length":
            return [("→".join(group), lengths[key])]
        return [(k, _length(forms[k].size, dim)) for k in group]

    left = values(rule.left, rule.dim)
    right = values(rule.right, rule.ref)
    return [
        (x / y, a, x, b, y) for a, x in left for b, y in right if rule.left != rule.right or a == b
    ]


def requirement_issues(
    plan: Record, targets: Structure, needs: Expectations, bindings: Mapping[str, list[str]]
) -> list[Record]:
    """由审核者给出语义对应，代码复算实际证据。角色缺失、借用其他角色、只写文字均不可放行。"""
    items = {m["id"]: m for m in plan["members"]}
    forms = {f.id: f for f in targets.forms}
    problems: list[Record] = []

    def note(code: str, key: str, reason: str) -> None:
        problems.append({"code": code, "id": key, "reason": reason})

    if set(bindings) != {r.id for r in needs.roles}:
        note("role_keys", "roles", "核验必须逐一覆盖所有独立角色")
    occupied: set[str] = set()
    valid: set[str] = set()
    chains = role_lengths(plan, targets, needs, bindings)
    incomplete: set[str] = set()
    for role in needs.roles:
        key = role.id
        ids = bindings.get(key, [])
        if not ids or set(ids) - items.keys():
            note("missing_role", key, f"缺少可定位的独立实物，要求 {role.feature}")
            continue
        if len(set(ids)) != len(ids) or occupied.intersection(ids):
            note("reused_role", key, "不同角色不得共享同一独立实体")
            continue
        occupied.update(ids)
        actual = sum(items[k].get("count") or 1 for k in ids)
        if role.segments:
            if actual != role.segments or key not in chains:
                note(
                    "chain_binding",
                    key,
                    f"单条角色需按近端至远端绑定完整的 {role.segments} 个独立核心节段。当前 {ids}，核对 chains.parts、长度及顺序，不要加入末端挂件。",
                )
                continue
        elif actual != role.count:
            note("role_count", key, f"实际展开 {actual} 件，独立要求 {role.count} 件")
            incomplete.add(key)
        if role.core and set(ids) - forms.keys():
            note("not_core", key, "核心角色须有独立截面和三轴包络，不能仅列为装饰或支撑")
            continue
        if role.cavity and any(forms[k].cavity != role.cavity for k in ids):
            note("opening", key, f"独立要求的空腔类型应为 {role.cavity}")
        valid.add(key)
    connections: set[frozenset[str]] = set()
    bearings: set[tuple[str, str]] = set()
    for edge in needs.relations:
        if not {edge.base, *edge.members} <= valid:
            continue
        # 跨链的外接点只能在明确的首尾端。链内相邻关系由链合同逐节验证。
        parts = [
            k
            for role_id in edge.members
            for k in (
                bindings[role_id][:1]
                if role_id in chains and edge.kind != "chain"
                else bindings[role_id]
            )
        ]
        base = bindings[edge.base][-1:] if edge.base in chains else bindings[edge.base]
        if edge.kind == "support":
            bearings.update((a, b) for a in base for b in parts)
        elif edge.kind == "chain":
            chain = [*base, *parts]
            connections.update(frozenset(pair) for pair in zip(chain[:-1], chain[1:], strict=True))
        elif edge.kind in ("fork", "touch", "insert", "clearance"):
            connections.update(frozenset((a, b)) for a in base for b in parts)
        if not _linked(edge, base, parts, items, plan, targets):
            note(
                "relation_" + edge.kind,
                edge.base,
                f"{base} 与 {parts} 未按 {edge.kind} 建立可验关系，请核对方向、中间件和展开数量",
            )
    # 只处理明确约定为其他关系的端点。独立清单没有提到的连接不能据此擅自否定。
    for bearing in targets.supports:
        # 已声明承重的角色由上面的完整集合与方向匹配负责，避免同一次换件报两个矛盾。
        if any(load == bearing.load for load, _ in bearings):
            continue
        for foot in bearing.bases:
            pair = (bearing.load, foot)
            if frozenset(pair) in connections:
                note(
                    "support_conflict",
                    bearing.load,
                    f"独立要求仅确认与 {foot} 的装配，未确认由其从下方承重。请复核 supports，取消无依据的承重，保留原接点。",
                )
    for r in needs.ratios:
        if not {r.left, r.right} <= valid - incomplete:
            continue
        ratios = [pair[0] for pair in comparisons(r, forms, bindings, chains)]
        if min(ratios) < r.low - 1e-8 or max(ratios) > r.high + 1e-8:
            note(
                "role_ratio",
                r.left,
                f"{r.left}.{r.dim}/{r.right}.{r.ref} 设计值 {min(ratios):.4g}~{max(ratios):.4g}，独立要求 {r.low:g}~{r.high:g}",
            )
    return problems
