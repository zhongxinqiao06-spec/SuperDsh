"""仅移动已确认贴根、但近端不汇合的独立分枝。保持其他物件、网格和结构合同。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_joint_probe import Probe
from toolkits.studio_chat.craft_load_probe import probe_load
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import _closest, _shell
from toolkits.studio_chat.workspace import encode, sha


def _propose(spec: Record, rows: list[Record]) -> tuple[Record, list[Record]]:
    trial = deepcopy(spec)
    objects = {obj["id"]: obj for obj in trial["objects"]}
    probe = Probe(spec)
    changes = []
    used: set[str] = set()
    for row in rows:
        witness = row.get("junction")
        if not witness or witness["verified"] or len(row["issues"]) != 1:
            continue
        arms = row["arms"]
        keys = {a["id"] for a in arms}
        root = witness["root"]
        if (
            len(keys) != row["expected"]
            or not keys <= objects.keys()
            or used.intersection(keys | {root})
            or any(".radial." in key for key in keys)
        ):
            continue
        # 平移量平方和的最小点为端面中心的均值。再投影到真实母件表面，不取包围盒表面。
        centers = np.asarray([a["near"] for a in arms])
        mid = centers.mean(axis=0)
        target = mid + _closest(_shell(np.broadcast_to(mid, (1, 3, 3))), probe.shell(root), 4096)
        moves = target - centers
        fractions = [
            float(np.linalg.norm(delta)) / a["length"] for delta, a in zip(moves, arms, strict=True)
        ]
        # 限在已有近端接触区（前四分之一）以内。大范围改挂须交回模型。
        if max(fractions) > 0.2:
            continue
        for delta, a in zip(moves, arms, strict=True):
            obj = objects[a["id"]]
            obj["position"] = (obj["position"] + delta).tolist()
        used.update(keys | {root})
        changes.append(
            dict(
                root=row["root"],
                point=target.tolist(),
                instances=[a["id"] for a in arms],
                shifts=moves.tolist(),
                relativeShifts=fractions,
            )
        )
    return trial, changes


def _preserved(before: Record, after: Record, changes: list[Record]) -> bool:
    """复核原实例、已满足端点及承托面，接受严格消除问题且没有新增问题的候选。"""
    if before["identity"] != after["identity"] or before["core"] != after["core"]:
        return False
    if len(after["issues"]) >= len(before["issues"]) or not set(after["issues"]) <= set(
        before["issues"]
    ):
        return False
    if any(r not in before["semantic"]["issues"] for r in after["semantic"]["issues"]):
        return False

    def connections(report: Record) -> set[tuple[str, str, str]]:
        return {
            (r["child"], r["parent"], r["end"])
            for r in report["joints"]["contacts"]
            if r["satisfied"]
        }

    def bearings(report: Record) -> set[tuple[str, str]]:
        return {
            (item["id"], c["base"])
            for support in report["load"]["supports"]
            for item in support.get("loads", [])
            for c in item["contacts"]
            if "center" in c
        }

    if connections(before) - connections(after) or bearings(before) - bearings(after):
        return False
    # 原本未合格的端点也不能借修复另一处分枝继续扩大脱离距离。
    gaps = {(r["child"], r["parent"], r["end"]): r["relative"] for r in after["joints"]["contacts"]}
    for prior_joint in before["joints"]["contacts"]:
        key = prior_joint["child"], prior_joint["parent"], prior_joint["end"]
        if (
            not prior_joint["satisfied"]
            and gaps.get(key, float("inf")) > prior_joint["relative"] + 1e-5
        ):
            return False
    prior = before["forms"]
    current = after["forms"]
    if [f["instance"] for f in prior] != [f["instance"] for f in current]:
        return False
    if any(
        not np.allclose(a["size"], b["size"], rtol=1e-5, atol=1e-6)
        for a, b in zip(prior, current, strict=True)
    ):
        return False
    verified = {
        r["root"]
        for r in after["load"]["branches"]
        if r.get("junction", {}).get("verified") and not r["issues"]
    }
    return all(r["root"] in verified for r in changes)


def fit_junctions(task: CreativeSession, spec: Record, plan: Record, targets: Structure) -> Record:
    """只对显式共享根端的分叉做一次联合试算。整批失败则原样返回，不追加模型请求。"""
    requests = [b.model_dump() for b in targets.branches if b.sharedRoot]
    if not requests or spec.get("seams") or spec.get("motions"):
        return spec
    evidence: Record = {"adopted": False}
    selected = spec
    try:
        groups = {m["id"]: m["instances"] for m in identity_report(plan, spec)["members"]}
        checks = probe_load(spec, groups, requests, [])
        if not any(r.get("junction", {}).get("verified") is False for r in checks["branches"]):
            return spec
        trial, changes = _propose(spec, checks["branches"])
        if not changes:
            return spec
        before = measure_core(spec, plan, targets)
        after = measure_core(trial, plan, targets)
        evidence.update(
            changes=changes,
            original=sha(encode(spec)),
            trial=sha(encode(trial)),
            before=before["load"]["branches"],
            after=after["load"]["branches"],
            oldIssues=len(before["issues"]),
            newIssues=len(after["issues"]),
        )
        if _preserved(before, after, changes):
            selected = trial
            evidence["adopted"] = True
    except ValueError as exc:
        evidence["reason"] = str(exc)[:200]
    task.save("junction-original", spec)
    task.save("junction-fit", evidence)
    return selected
