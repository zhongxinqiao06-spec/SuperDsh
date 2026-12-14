"""设计修订前后的核心件身份继承。只验证明确声明的替换，不按名称、题材或形容词猜测。"""

from itertools import pairwise
from typing import Literal

from pydantic import Field

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_expectations import RoleId
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record


class Split(Contract):
    """将一个旧核心原型替换为有序、全新的独立核心件。fork 按分枝表顺序，chain 从近端到远端。"""

    source: RoleId
    kind: Literal["fork", "chain"]
    parts: list[RoleId] = Field(min_length=2, max_length=18)


def split_sources(
    plan: Record, targets: Structure, retire: list[str], splits: list[Split], history: list[Record]
) -> set[str]:
    """只准完整替换旧原型。已撤销的名字不复用，继承者不能再作为新来源形成跨轮次循环。"""
    old = {m["id"]: m for m in plan["members"]}
    forms = {f.id: f for f in targets.forms}
    reserved = set(old) | {row["source"] for row in history}
    locked = {k for row in history for k in row["parts"]}
    sources: set[str] = set()
    for split in splits:
        key, parts = split.source, split.parts
        if (
            key in sources
            or key not in retire
            or key not in forms
            or key in locked
            or key not in old
            or old[key].get("tier") != "core"
        ):
            raise ValueError("lineage 来源须为本轮 retire 中唯一的原核心件，不可重复拆解继承件")
        if set(parts) & reserved or len(set(parts)) != len(parts):
            raise ValueError("lineage 的每个继承件必须使用各自全新的 ID，不得重用或循环")
        item = old[key]
        count = item.get("count") or 1
        if count > 1 and (split.kind != "fork" or count != len(parts)):
            raise ValueError(f"{key} 原有 {count} 个实例，必须等量展开为独立分枝")
        if (
            forms[key].cavity != "none"
            or item.get("continuous")
            or item.get("endFit")
            or item.get("insertPose")
            or item.get("joint") not in {"free", "touch"}
            or any(key in chain["parts"] for chain in plan.get("chains", []))
            or any(b.root == key for b in targets.branches)
        ):
            raise ValueError("不能以拆分解除原有空腔、接缝、安装、链段或根件约束")
        if split.kind == "fork" and (item.get("joint") != "touch" or not item.get("parent")):
            raise ValueError("真实共根分叉必须继承原有直接贴合的父件")
        sources.add(key)
        reserved.update(parts)
    return sources


def _joints(plan: Record) -> set[tuple[str, str, str, str | None]]:
    return {
        (j["child"], j["parent"], j.get("end", "auto"), j.get("via"))
        for j in plan.get("joints", [])
    }


def _supports(targets: Structure) -> set[tuple[str, str]]:
    return {(s.load, base) for s in targets.supports for base in s.bases}


def _external(
    old: Record, targets: Structure, plan: Record, updated: Structure, split: Split
) -> None:
    source, parts = split.source, split.parts
    members = {m["id"]: m for m in plan["members"]}
    # 挂在原件上的外部子件须重新指向真实继承者。不能随原件删除，或偷换成无连接关系。
    for item in old["members"]:
        if item.get("parent") == source:
            child = members.get(item["id"], {})
            if (
                child.get("parent") not in parts
                or child.get("joint") != item["joint"]
                or (child.get("count") or 1) != (item.get("count") or 1)
            ):
                raise ValueError(f"{source} 的外接子件 {item['id']} 丢失或改挂")
    joints = _joints(plan)
    for child, parent, end, via in _joints(old):
        if source not in (child, parent, via):
            continue
        # 分枝继承同一有向父端。串联拆段时首尾分别留在首段和末段，中间接点按原外部身份验收。
        choices = parts
        if child == source and split.kind == "chain" and end in {"start", "end"}:
            choices = [parts[0 if end == "start" else -1]]
        matches = [
            (
                part if child == source else child,
                part if parent == source else parent,
                end,
                part if via == source else via,
            )
            in joints
            for part in choices
        ]
        if not (all(matches) if child == source and split.kind == "fork" else any(matches)):
            raise ValueError(f"拆解 {source} 时不可丢失或换向外接点 {child}→{parent} 的 {end} 端")
    supports = _supports(updated)
    for load, base in _supports(targets):
        if source in (load, base):
            matches = [
                (p if load == source else load, p if base == source else base) in supports
                for p in parts
            ]
            if not (all(matches) if split.kind == "fork" else any(matches)):
                raise ValueError(f"拆解 {source} 时不可取消外部承托关系")


def _connections(
    plan: Record, targets: Structure, parts: list[str]
) -> list[list[str | int | None]]:
    # 只冻结实际涉及本组的连接。升级尺寸、分段数或其他组件不改变身份。
    names = set(parts)
    result: list[list[str | int | None]] = []
    for item in plan["members"]:
        if item["id"] in names or item.get("parent") in names:
            result.append(
                ["link", item["id"], item.get("parent"), item["joint"], item.get("count") or 1]
            )
    for edge in sorted(_joints(plan), key=str):
        if names.intersection((edge[0], edge[1], edge[3])):
            result.append(["joint", *edge])
    for pair in sorted(_supports(targets)):
        if names.intersection(pair):
            result.append(["support", *pair])
    return result


def _check_graph(plan: Record, targets: Structure, row: Record) -> None:
    parts, root = row["parts"], row["root"]
    items = {m["id"]: m for m in plan["members"]}
    forms = {f.id: f for f in targets.forms}
    for name in parts:
        item = items.get(name)
        if (
            not item
            or item.get("tier") != "core"
            or (item.get("count") or 1) != 1
            or (name not in forms or forms[name].cavity != "none")
        ):
            raise ValueError(f"继承件 {name} 必须是有独立形态的单个实心核心件")
        if row["visible"] and not item.get("show"):
            raise ValueError(f"{name} 未保留原型的可见性要求")
    if root and (root not in items or (items[root].get("count") or 1) != 1):
        raise ValueError("继承件的父端必须唯一")
    first = items[parts[0]]
    if first.get("parent") != root or first["joint"] != row["joint"]:
        raise ValueError("继承件未保留原型的父端")
    required = row["features"]
    if row["kind"] == "fork":
        if any(
            items[k].get("parent") != root
            or items[k]["joint"] != "touch"
            or items[k].get("continuous")
            for k in parts
        ) or not any(
            b.root == root
            and b.sharedRoot
            and b.arms == parts
            and b.count == len(parts)
            and (not row["opposedAxis"] or b.opposedAxis == row["opposedAxis"])
            and (not row["fused"] or b.fused)
            for b in targets.branches
        ):
            raise ValueError(
                "分枝须按 parts 顺序逐一直接 touch 原父件，保留真实 sharedRoot 与展开约束"
            )
        if any(f not in items[k].get("features", []) for f in required for k in parts):
            raise ValueError("分枝必须保留旧核心原型声明的区域与表面特征")
    else:
        if not any(c["parts"] == parts for c in plan.get("chains", [])):
            raise ValueError("肢段继承必须声明同序的 chains.parts")
        links = _joints(plan)
        for a, b in pairwise(parts):
            item = items[b]
            direct = item.get("parent") == a and item["joint"] == "touch"
            if not direct and not (
                item.get("parent") is None
                and item["joint"] == "free"
                and any(
                    (b, a, e, None) in links or (a, b, e, None) in links
                    for e in ("start", "end", "auto", "body")
                )
            ):
                raise ValueError("肢段之间必须按序直接贴合，不得借中间件跳接")
        for feature in required:
            zone = feature.get("zone")
            choices = parts[:1] if zone == "start" else parts[-1:] if zone == "end" else parts
            if not any(feature in items[k].get("features", []) for k in choices):
                raise ValueError("连续肢段不可丢失区域、表面特征或互换首尾")


def validate_lineage(plan: Record, targets: Structure, lineage: list[Record]) -> None:
    """在每轮校验过的装配图上复核可信审计记录。输入只来自宿主，不接受模型传入历史。"""
    if not lineage:
        return
    targets.bind(plan)
    ids = {m["id"] for m in plan["members"]}
    used: set[str] = set()
    for row in lineage:
        names = {row["source"], *row["parts"]}
        if row["source"] in ids or names & used or len(names) != row["requiredCount"] + 1:
            raise ValueError("已撤销身份不可复用，继承件不得交叉或重复拆解")
        used.update(names)
        _check_graph(plan, targets, row)
        actual = _connections(plan, targets, row["parts"])
        if any(edge not in actual for edge in row["connections"]):
            raise ValueError("不可撤销或改挂已冻结的拆件外接点")


def audit_splits(
    old: Record, previous: Structure, plan: Record, targets: Structure, splits: list[Split]
) -> list[Record]:
    """按真实的新装配关系生成可冻结审计。签名与提交由调用方在整案确认后处理。"""
    members = {m["id"]: m for m in old["members"]}
    rows = []
    for split in splits:
        source = members[split.source]
        root = source.get("parent")
        branch = next(
            (b for b in targets.branches if b.root == root and b.arms == split.parts), None
        )
        row: Record = {
            **split.model_dump(),
            "root": root,
            "originalCount": source.get("count") or 1,
            "requiredCount": len(split.parts),
            "visible": source.get("show", False),
            "joint": source["joint"],
            "features": [f.copy() for f in source.get("features", [])],
            "opposedAxis": branch.opposedAxis if branch else None,
            "fused": bool(branch and branch.fused),
            "connections": _connections(plan, targets, split.parts),
        }
        _external(old, previous, plan, targets, split)
        rows.append(row)
    return rows
