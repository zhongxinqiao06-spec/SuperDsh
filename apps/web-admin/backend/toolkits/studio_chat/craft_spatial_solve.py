"""一般多端静态装配的局部平移求解。连接、支承、形状和端点均以原设计为准。"""

from copy import deepcopy
from itertools import chain

import numpy as np

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_identity import _families, identity_report
from toolkits.studio_chat.craft_joint_probe import Probe, joint_regressions, joint_report
from toolkits.studio_chat.craft_multijoint import _semantic_veto
from toolkits.studio_chat.craft_spatial_solve_graph import Link, solve_graph, verify_motion
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.workspace import encode, sha


def _constraints(
    spec: Record, plan: Record, targets: Structure, locked: frozenset[str]
) -> tuple[list[Link], set[str], set[str]]:
    identity = identity_report(plan, spec)
    groups = {m["id"]: m["instances"] for m in identity["members"]}
    ids, arrays = _families(spec)
    if len(ids) > 64:
        return [], set(), set()
    if not locked <= ids:
        raise ValueError("锁定对象必须是存在的实例")
    # 保留其他求解器负责的几何合同，尤其不能把插入、共缝或同轴嵌合改成外表面相贴。
    fixed = set(locked).union(chain.from_iterable(arrays.values()))
    fixed.update(ids.difference(chain.from_iterable(groups.values())))
    protected = {m["id"] for m in identity["members"] if m["status"] not in {"direct", "alias"}}
    protected.update(f.id for f in targets.forms if f.cavity == "open")
    for branch in targets.branches:
        if branch.fused:
            protected.update([branch.root, *branch.arms])
    for row in identity["members"]:
        if "containedIn" in row:
            fixed.add(row["containedIn"])
    for link in identity["links"]:
        if link["status"] == "unverified":
            protected.update((link["child"], link["parent"]))
    roots: set[str] = set()
    for member in plan["members"]:
        key = member["id"]
        if member.get("tier") == "core" and not member.get("parent"):
            roots.update(groups.get(key, []))
        if member.get("endFit"):
            protected.add(key)
            protected.update(j["parent"] for j in plan.get("joints", []) if j["child"] == key)
        if member.get("profile") == "vessel":
            protected.add(key)
        if member["joint"] in ("inside", "clearance", "insert") or member.get("continuous"):
            protected.update([key, member["parent"]])
    fixed.update(k for name in protected for k in groups.get(name, []))
    links: set[Link] = {(a, b, "body") for a, b in identity["pairs"]}
    if plan.get("joints"):
        report = joint_report(plan, spec)
        if report["unverified"]:
            raise ValueError("多端连接未能唯一绑定或量测")
        for item in report["contacts"]:
            if item["source"] == "plan":
                end = item["end"]
                links.add((item["child"], item["parent"], "body" if end == "auto" else end))
    # 设计明确为单件承重时，各支座均须承接它。重复组的邻接不能靠笛卡尔积猜测。
    for support in targets.supports:
        loads = groups.get(support.load, [])
        for key in support.bases:
            bases = groups.get(key, [])
            if len(loads) == len(bases) == 1:
                links.add((loads[0], bases[0], "body"))
    active = sorted((a, b, end) for a, b, end in links if a not in fixed or b not in fixed)
    return active, fixed, roots


def _bearings(report: Record) -> set[tuple[str, str]]:
    return {
        (item["id"], c["base"])
        for support in report["load"]["supports"]
        for item in support.get("loads", [])
        for c in item["contacts"]
        if "center" in c
    }


def _recheck(before: Record, after: Record, moved: set[str]) -> None:
    if before["identity"] != after["identity"] or before["core"] != after["core"]:
        raise ValueError("不得改变设计身份")
    if [f["instance"] for f in before["forms"]] != [f["instance"] for f in after["forms"]] or any(
        not np.allclose(a["size"], b["size"], rtol=1e-5, atol=1e-6)
        for a, b in zip(before["forms"], after["forms"], strict=True)
    ):
        raise ValueError("核心件实际尺寸变化")
    if (
        not set(after["issues"]) <= set(before["issues"])
        or _semantic_veto(before["semantic"], after["semantic"])
        or before["joints"]["unverified"]
        or after["joints"]["unverified"]
        or joint_regressions(before["joints"], after["joints"])
        or _bearings(before) - _bearings(after)
    ):
        raise ValueError("全量复检发现装配退化")
    for support in after["load"]["supports"]:
        for load in support.get("loads", []):
            involved = {load["id"], *(c["base"] for c in load["contacts"])}
            if support["issues"] and moved.intersection(involved):
                raise ValueError("移动后的承重关系未能通过支撑面和形心验证")


def fit_spatial(
    task: CreativeSession,
    spec: Record,
    plan: Record,
    targets: Structure,
    *,
    locked: frozenset[str] = frozenset(),
) -> Record:
    """联合解算相连构件的位置。locked 是固定的实例 ID，模型与输入均不被修改。"""
    if spec.get("motions") or spec.get("seams") or not plan.get("members"):
        return spec
    log: Record = {"adopted": False}
    selected = spec
    try:
        links, fixed, roots = _constraints(spec, plan, targets, locked)
        if len({frozenset((a, b)) for a, b, _ in links}) < 2 or len(links) > 32:
            return spec
        probe = Probe(spec)
        moves, normals = solve_graph(probe, links, fixed, roots, log)
        if not moves:
            return spec
        trial = deepcopy(spec)
        for obj in trial["objects"]:
            if obj["id"] in moves:
                obj["position"] = (probe.items[obj["id"]].position + moves[obj["id"]]).tolist()
        log["moves"] = {key: v.tolist() for key, v in sorted(moves.items())}
        log["verified"] = verify_motion(probe, Probe(trial), moves, normals, links)
        log["partial"] = any("reason" in row for row in log["groups"])
        before, after = measure_core(spec, plan, targets), measure_core(trial, plan, targets)
        log.update(oldIssues=len(before["issues"]), newIssues=len(after["issues"]))
        _recheck(before, after, set(moves))
        selected = trial
        log.update(adopted=True, trial=sha(encode(trial)))
    except (ValueError, np.linalg.LinAlgError) as exc:
        log["reason"] = str(exc)[:200]
    task.save("spatial-original", spec)
    task.save("spatial-fit", {**log, "original": sha(encode(spec))})
    return selected
