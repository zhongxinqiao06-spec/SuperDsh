"""跨修订追踪已声明的拓扑义务，局部修复只提交新的待审设计。"""

import re

from toolkits.studio_chat.craft_expectations import Expectations
from toolkits.studio_chat.craft_mounts import axial_layout
from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_plan_checks import plan_issues
from toolkits.studio_chat.craft_requirements import requirement_issues
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record

_PAIR = re.compile(
    r"(?:左右|上下|双侧|两侧|对称|两边).{0,18}(?:各一|两|双|2)(?:片|条|个|根)?(?:叶|枝|臂|瓣|叉)"
)
_NOT_PAIR = re.compile(r"不是|没有|无分|未分|并非|不分|单片|单体|一整|取消|禁止|仅一|不要")


def follow_split(
    old: Record,
    plan: Record,
    targets: Structure,
    claims: list[Record],
    needs: Expectations,
    bindings: dict[str, list[str]],
) -> tuple[list[Record], Expectations, list[Record]]:
    """追踪同一挂点由单一非核心原型拆出的双枝。保留原承诺，在新一轮完整复核前增严数量。"""
    before = {m["id"]: m for m in old["members"]}
    after = {m["id"]: m for m in plan["members"]}
    changes = []
    evidence = needs.model_dump()
    updated = list(claims)
    for index, claim in enumerate(claims):
        key = claim["id"]
        item = before.get(key)
        if (
            claim["kind"] != "fork"
            or claim["count"] != 2
            or not item
            or key in after
            or item.get("tier") == "core"
            or item.get("joint") != "touch"
            or (item.get("count") or 1) != 1
        ):
            continue
        root = item["parent"]
        roles = [name for name, ids in bindings.items() if key in ids]
        if len(roles) != 1 or bindings[roles[0]] != [key]:
            continue
        role = next((r for r in evidence["roles"] if r["id"] == roles[0]), None)
        if (
            not role
            or role["count"] not in (1, 2)
            or (
                role["count"] == 1
                and (not _PAIR.search(role["feature"]) or _NOT_PAIR.search(role["feature"]))
            )
        ):
            continue
        # 独立声明须把这一组挂到同一根上，且两件都是这次新造的实际枝。数量对齐不替代几何验收。
        if not any(
            edge.kind in ("touch", "fork")
            and bindings.get(edge.base) == [root]
            and roles[0] in edge.members
            for edge in needs.relations
        ):
            continue
        match = [
            b
            for b in targets.branches
            if b.root == root and b.count == 2 and b.sharedRoot and len(b.arms) == 2
        ]
        if len(match) != 1 or any(
            a in before or after[a].get("parent") != root or after[a].get("joint") != "touch"
            for a in match[0].arms
        ):
            continue
        if sum(m.get("parent") == root and m["id"] not in after for m in before.values()) != 1:
            continue
        changes.append(
            {
                "retired": key,
                "root": root,
                "arms": match[0].arms,
                "role": roles[0],
                "originalCount": role["count"],
                "requiredCount": 2,
                "evidence": claim["evidence"],
            }
        )
        role["count"] = 2
        updated[index] = {**claim, "id": root}
    if not changes:
        return claims, needs, []
    try:
        revised = Expectations.model_validate(evidence)
    except ValueError:
        return claims, needs, []
    return updated, revised, changes


def propose_end_fit(
    plan: Record,
    targets: Structure,
    needs: Expectations,
    bindings: dict[str, list[str]],
    candidate: Record,
) -> Record | None:
    """只取无效修订中明确的安装意图，其它字段一概不用。旧方案必须已有同轴双接点和独立角色证据。"""
    rows = candidate.get("members")
    if not isinstance(rows, list) or len(rows) > 26 or not all(isinstance(m, dict) for m in rows):
        return None
    requests = [m for m in rows if m.get("endFit") is not None]
    if len(requests) != 1:
        return None
    key = requests[0].get("id")
    if not isinstance(key, str) or sum(m.get("id") == key for m in rows) != 1:
        return None
    items = {m["id"]: m for m in plan["members"]}
    rod = items.get(key)
    if (
        not rod
        or rod.get("profile") != "rod"
        or rod.get("endFit")
        or targets.supports
        or targets.branches
        or requirement_issues(plan, targets, needs, bindings)
    ):
        return None
    links = [e for e in plan["joints"] if e["child"] == key and not e.get("via")]
    if len(links) != 2 or {e["end"] for e in links} != {"start", "end"}:
        return None
    # 模型偶尔把两个既有端点也展开在安装模式内。只有逐端完全相符才接受它的模式，
    # 不从失败的修订中搬运任何坐标、尺寸、挂点或额外约束。
    intent = requests[0]["endFit"]
    if isinstance(intent, dict):
        if intent.keys() != {"start", "end", "type"} or intent["type"] != "seat":
            return None
        for edge in links:
            joint = intent[edge["end"]]
            if not isinstance(joint, dict) or joint not in (
                {"parent": edge["parent"]},
                {"parent": edge["parent"], "target": edge["parent"]},
            ):
                return None
    elif intent != "seat":
        return None
    heads = {e["parent"] for e in links}
    if len(heads) != 2 or any(items[k].get("profile") != "volume" for k in heads):
        return None
    actual = set()
    for edge in needs.relations:
        if edge.kind != "touch":
            continue
        for role in edge.members:
            a, b = bindings.get(edge.base), bindings.get(role)
            if a and b and len(a) == len(b) == 1 and key in (a[0], b[0]):
                actual.add(b[0] if a[0] == key else a[0])
    if actual != heads:
        return None
    try:
        proposed = validated_plan(
            {
                **plan,
                "members": [
                    {**m, "endFit": "seat"} if m["id"] == key else m for m in items.values()
                ],
            }
        )
        targets.bind(proposed)
        if plan_issues(proposed, targets, []) or requirement_issues(
            proposed, targets, needs, bindings
        ):
            return None
    except (KeyError, ValueError, StopIteration):
        return None
    return proposed


def synchronize_fit(task: CreativeSession, stage: str, plan: Record, targets: Structure) -> Record:
    """锁定程序求得的双端位姿，限制模型只同步文字。修订者无权限改动实体、数量或安装关系。"""
    layout = axial_layout(plan, targets)
    involved = {m["id"] for m in plan["members"] if m.get("endFit")}
    keys = involved | {e["parent"] for e in plan["joints"] if e["child"] in involved}
    if not layout or not involved:
        raise ValueError("双端方案未得到可用尺寸")

    def check(r: Record) -> None:
        if (
            set(r) != {"proportions", "shapes"}
            or not isinstance(r["shapes"], dict)
            or set(r["shapes"]) != keys
        ):
            raise ValueError("只允许同步整体描述和指定成员的造型文字")
        for key, text in {**r["shapes"], "总述": r["proportions"]}.items():
            if (
                not isinstance(text, str)
                or not text.strip()
                or len(text) > (700 if key == "总述" else 230)
            ):
                raise ValueError("同步描述缺失或过长")
        assemble(r)

    def assemble(r: Record) -> Record:
        return validated_plan(
            {
                **plan,
                "proportions": r["proportions"],
                "members": [
                    {**m, "shape": r["shapes"][m["id"]]} if m["id"] in keys else m
                    for m in plan["members"]
                ],
            }
        )

    result = task.ask(
        stage,
        "双端安装方案由几何求解器重新定位，原装配文字已过时。严格按已算出的相对中心、嵌合深度与总长，统一成员文字。不要重新推算坐标。保留原有造型、颜色、材质和用途。仅返回 JSON {proportions:总述,shapes:{指定ID:完整造型文字}}。单件描述限180字。不要输出装配表或审核结论。",
        {
            "原装配": plan,
            "需同步的成员ID": sorted(keys),
            "冻结尺寸": {f.id: f.size for f in targets.forms},
            **layout,
        },
        check,
        attempts=1,
    )
    return assemble(result)
