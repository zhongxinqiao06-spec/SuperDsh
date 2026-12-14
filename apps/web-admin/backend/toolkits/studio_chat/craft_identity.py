"""跟踪装配图中的设计件与实际三维实例。模型只能声明对应关系，不能改写原始设计或几何。"""

from collections import Counter

import numpy as np

from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene_contacts import _closest, _parts
from toolkits.studio_chat.scene_geometry import expand_arrays, prepare_rest


def _families(hero: Record) -> tuple[set[str], dict[str, list[str]]]:
    """只认编译器生成的阵列 ID，普通相似名称不合并。"""
    objects = {o["id"]: o["mesh"] for o in hero.get("objects", [])}
    groups: dict[str, list[str]] = {}
    for key, mesh in objects.items():
        base, marker, suffix = key.rpartition(".radial.")
        if marker and suffix.isdecimal() and objects.get(base) == mesh:
            groups.setdefault(base, [base]).append(key)
    for array in hero.get("arrays", []):
        root = array["id"]
        if root in objects:
            # 独立实例优先，避免同名阵列的前缀替换掉原来可追踪的实体。
            continue
        groups[root] = [
            f"{root}.{row}.{col}"
            for row in range(array.get("rows", 1))
            for col in range(array["count"])
        ]
    expanded: Record = expand_arrays(hero)
    return {o["id"] for o in expanded.get("objects", [])}, groups


def _bind(plan: Record, hero: Record, proposal: Record) -> list[Record]:
    ids, families = _families(hero)
    required = {r["id"] for r in plan.get("members", [])}
    # 局部返修可只传子件。被其显式指向且已存在的父件仍为固定锚点。
    anchors = {
        r["parent"]
        for r in plan.get("members", [])
        if r.get("parent") in ids and r["parent"] not in required
    }
    required |= anchors
    exact = required & ids
    claimed = {k for name in required if name not in ids for k in families.get(name, [])}
    available = ids - exact - claimed
    claims: dict[str, list[str]] = {}
    pending = required - exact - families.keys()
    raw = proposal.get("bindings", {})
    merged = proposal.get("merged", {})
    if not isinstance(raw, dict) or not isinstance(merged, dict):
        raw, merged = {}, {}
    # 先收齐全表再检测一件多领，结果不能依赖 Flash 返回顺序。
    for key in pending:
        items = raw.get(key)
        if (
            isinstance(items, list)
            and 1 <= len(items) <= 32
            and all(isinstance(v, str) and v in available for v in items)
            and len(set(items)) == len(items)
            and key not in merged
        ):
            claims[key] = items
    repeated = Counter(item for names in claims.values() for item in names)
    accepted = {key: names for key, names in claims.items() if all(repeated[v] == 1 for v in names)}
    reserved = exact | {item for names in accepted.values() for item in names}
    rows: list[Record] = []
    for key in [r["id"] for r in plan.get("members", [])] + sorted(anchors):
        instances: list[str] = []
        status = "missing"
        if key in exact or key in families:
            instances = [i for i in families.get(key, [key]) if i == key or i not in reserved]
            status = "array" if len(instances) > 1 or key not in exact else "direct"
        elif key in accepted:
            instances = accepted[key]
            status = "split" if len(instances) > 1 else "alias"
        elif key in raw and raw[key] != []:
            status = "conflict"
        elif isinstance(merged.get(key), str) and merged[key] in ids:
            status = "merged"
        row: Record = {"id": key, "status": status, "instances": instances}
        if status == "merged":
            row["containedIn"] = merged[key]
        rows.append(row)
    return rows


def _repeated_links(plan: Record, members: list[Record], hero: Record) -> Record:
    """仅冻结设计为等量成对的两组，每件需唯一邻接，其他目标必须有包围盒分离证据。"""
    designs = {m["id"]: m for m in plan.get("members", [])}
    groups = {m["id"]: m["instances"] for m in members}
    frozen: Record = {}
    for name, row in designs.items():
        n = row.get("count")
        parent = row.get("parent")
        if row.get("joint") != "touch" or not n or n < 2:
            continue
        a, b = groups[name], groups.get(parent, [])
        if n != designs.get(parent, {}).get("count") or len(a) != n or len(b) != n:
            continue
        parts = _parts(hero, set(a + b))
        links = []
        for key in a:
            child = parts[key]
            possible = []
            for target in b:
                p = parts[target]
                lower = np.maximum(np.maximum(child.low - p.high, p.low - child.high), 0)
                if np.linalg.norm(lower) <= 0.12 * min(child.size, p.size):
                    possible.append(target)
            if len(possible) != 1:
                break
            chosen = possible[0]
            other = parts[chosen]
            if np.linalg.norm(_closest(child, other, 4096)) > 0.06 * min(child.size, other.size):
                break
            links.append([key, chosen])
        if len(links) == n and {pair[1] for pair in links} == set(b):
            frozen[name] = links
    return frozen


def _links(plan: Record, members: list[Record]) -> list[Record]:
    """分拆件可分别接到唯一父件。多个父件只认预先核实且实例完整的双射。"""
    parts = {r["id"]: r for r in members}
    result: list[Record] = []
    for row in plan.get("members", []):
        if row["joint"] != "touch":
            continue
        child, parent = row["id"], row["parent"]
        a, b = parts[child], parts.get(parent, {})
        targets = b.get("instances", [])
        pairs: list[list[str]] = []
        status = "unverified"
        reason = ""
        if not a["instances"] or not targets:
            reason = "缺失、合并、冲突或已删除"
        elif len(targets) > 1 and (frozen := plan.get("repeatedLinks", {}).get(child)):
            if (
                len(frozen) == len(a["instances"]) == len(targets)
                and {x for x, _ in frozen} == set(a["instances"])
                and {y for _, y in frozen} == set(targets)
            ):
                pairs = [list(pair) for pair in frozen]
                status = "resolved"
            else:
                reason = "成对阵列成员缺失"
        elif len(targets) > 1 or targets[0] in a["instances"]:
            reason = "目标不唯一或自连接"
        else:
            pairs = [[c, targets[0]] for c in a["instances"]]
            status = "direct" if a["status"] == b["status"] == "direct" else "resolved"
        result.append(
            {
                "child": child,
                "parent": parent,
                "status": status,
                "instances": pairs,
                "reason": reason,
            }
        )
    # 优先保留独立连接。超过求解器上限时按整组排除，不把抽样测量记作全组成功。
    remaining = 32
    for item in sorted(result, key=lambda r: len(r["instances"])):
        if len(item["instances"]) > remaining:
            item.update(status="unverified", reason="超出整组测量预算", instances=[])
        remaining -= len(item["instances"])
    return result


def identity_report(plan: Record, hero: Record) -> Record:
    """按当前真实网格实例复核冻结的身份表，任何一项缺失时整组撤销，不把删件当作无缝。"""
    stored = plan.get("identity")
    if stored is None:
        members = _bind(plan, hero, {})
    else:
        ids, _ = _families(hero)
        members = []
        for entry in stored:
            item = dict(entry)
            if not set(item["instances"]) <= ids or item.get("containedIn") not in ids | {None}:
                item.update(status="removed", instances=[])
            members.append(item)
    links = _links(plan, members)
    counts = {
        key: sum(r["status"] == key for r in links) for key in ("direct", "resolved", "unverified")
    }
    return {
        "members": members,
        "links": links,
        "counts": {"planned": len(links), **counts},
        "pairs": [pair for row in links for pair in row["instances"]],
    }


_MATCH = """
只做三维装配图与已制成模型的身份核查。输出 {bindings:{待核对设计ID:[确实对应的实例ID]},merged:{待核对设计ID:已合并到的单个实体ID}}。
严格按位置、功能、形态和装配关系对应。对缩写、重命名给出一对一对应。若同一件拆成多个独立附件，
只有每个附件都该接到原父件时才在数组中列出全部。每个实例只能被bindings引用一次，不能占用已有直接对应。
若实物与其他设计件融为一体不能分辨独立边界，则只列入merged，不强制接合。缺失、无法确定或外观近似而功能不同的一律省略该键，不写空列表，禁止把缺件随意挂到主体上。重复件列出全部实际实例ID，不得只列首件。坐标为世界坐标。
"""


def _catalogue(hero: Record, ids: set[str]) -> list[list[object]]:
    scene, mesh = prepare_rest(hero)
    rows: list[list[object]] = []
    for index, obj in enumerate(scene.objects):
        if obj.id not in ids:
            continue
        points = mesh.triangles[mesh.owner == index].reshape(-1, 3)
        center = (points.max(axis=0) + points.min(axis=0)) / 2
        rows.append(
            [
                obj.id,
                obj.mesh,
                obj.material,
                center.round(3).tolist(),
                np.ptp(points, axis=0).round(3).tolist(),
            ]
        )
    return rows


def resolve_plan(task: CreativeSession, plan: Record, hero: Record) -> Record:
    """首次定稿时冻结映射。低预算或非法提案只保留确定身份，禁止低置信推测接合。"""
    direct = _bind(plan, hero, {})
    known = {r["id"]: r["instances"] for r in direct if r["instances"]}
    pending = [m for m in plan.get("members", []) if m["id"] not in known]
    ids, _ = _families(hero)
    proposal: Record = {}
    reserve = 14 if task.budget >= 28 and any(row.get("show") for row in pending) else 16
    if pending and ids and len(ids) <= 128 and task.budget - task.calls >= reserve:
        try:
            proposal = task.ask(
                "identity-map",
                _MATCH,
                {
                    "待核对设计": pending,
                    "已直接对应": known,
                    "实例[id,网格,材质,中心,尺寸]": _catalogue(hero, ids),
                },
                lambda _: None,
                attempts=1,
            )
        except InvalidCandidate:
            task.save("identity-unavailable", {"reason": "映射答复无效，保留确定身份"})
    result = {**plan, "identity": _bind(plan, hero, proposal)}
    if links := _repeated_links(plan, result["identity"], hero):
        result["repeatedLinks"] = links
    task.save("identity", identity_report(result, hero))
    return result
