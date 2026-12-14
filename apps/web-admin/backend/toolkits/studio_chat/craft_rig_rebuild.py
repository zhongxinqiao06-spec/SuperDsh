"""用低分辨率量测引导局部重建，保留已锁定的关节、角度和身份。"""

from collections.abc import Iterator
from itertools import combinations

import numpy as np

from toolkits.studio_chat.craft_proxy import prefer_proxy
from toolkits.studio_chat.craft_rig_design import RigDraft
from toolkits.studio_chat.craft_rig_geometry import separation
from toolkits.studio_chat.craft_rig_layout import Placement, layout_rig
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record


def alternate_entries(plan: Record, layout: Placement, evidence: Record) -> Iterator[RigDraft]:
    """只为分离尚未证实的同口长件提出共同偏航。保持各入口、倾角、相对夹角及截面。"""
    rows = evidence.get("shell", {}).get("vessels", [])
    conflicts = [r for r in rows if any(i.get("unresolvedPair") for i in r["inserts"])]
    if len(conflicts) != 1:
        return
    row = conflicts[0]
    parent = row["id"]
    unresolved = sum("unresolvedPair" in i for i in row["inserts"])
    if unresolved != len(evidence["issues"]):
        return
    parts = layout.rig["parts"]
    lip = max(parts[parent]["start"][1], parts[parent]["end"][1])
    rods = {}
    for member in plan["members"]:
        if member.get("parent") != parent or member["joint"] != "insert":
            continue
        key = member["id"]
        node = layout.design.parts[key]
        if (member.get("insertPose") or {}).get("offset") is None or not node.axis or node.bend:
            return
        start, end = np.array([parts[key]["start"], parts[key]["end"]])
        if (start[1] - lip) * (end[1] - lip) >= 0:
            return
        pivot = start + (end - start) * ((lip - start[1]) / (end[1] - start[1]))
        rods[key] = pivot, np.array([start, end]) - pivot, max(parts[key]["radius"])
    if len(rods) < 2:
        return
    # 固定开销的中心线初筛，不在三角面上穷举所有组合。优先小幅调整，保留净距最大的备选。
    options = []
    for step in range(1, 7):
        for sign in (-1, 1):
            t = sign * step * np.pi / 12
            c, s = np.cos(t), np.sin(t)
            turn = np.array([[c, 0, -s], [0, 1, 0], [s, 0, c]])
            lines = {k: p + d @ turn.T for k, (p, d, _) in rods.items()}
            gap = min(
                separation(lines[a], lines[b])[0] / (rods[a][2] + rods[b][2])
                for a, b in combinations(rods, 2)
            )
            if gap > 1:
                options.append((step, gap, turn))
    # 不采纳唯一依据为中心线间距的修改。调用方须重新解算、验收三视图并复测整组网格。
    for _, _, rotation in sorted(options, key=lambda row: (row[0], -row[1]))[:3]:
        draft = layout.design.model_copy(deep=True)
        for k in rods:
            draft.parts[k].axis = (rotation @ np.asarray(draft.parts[k].axis, dtype=float)).tolist()
        yield draft


def _directions(plan: Record, current: Placement) -> Iterator[RigDraft]:
    # 旋转单节会带动后续整段平移；硬锚、固定折角和多链复用的关节不参与局部搜索。
    paths = plan.get("chains", [])
    members = {m["id"]: m for m in plan["members"]}
    solved = current.rig["parts"]
    faults = current.proxy["faults"]
    for path in paths:
        keys = path["parts"]
        if path.get("angles") or any(current.design.parts[k].end for k in keys):
            continue
        if any(set(keys) & set(other["parts"]) for other in paths if other is not path):
            continue
        parent = members[keys[0]].get("parent")
        if parent not in solved:
            continue
        outward = np.subtract(solved[keys[0]]["start"], solved[parent]["center"])
        if np.linalg.norm(outward) < 1e-7:
            continue
        outward /= np.linalg.norm(outward)
        for key in keys:
            affected = any(
                (name.startswith("fold.") and key in name[5:].split("→"))
                or name == "occluded." + key
                or (name.startswith("collision.") and key in name.split(".")[1:])
                for name in faults
            )
            if not affected:
                continue
            # 优先沿原姿态所在平面展开；正交分量指向外侧，不挑选某一题材的惯用姿态。
            direction = np.subtract(solved[key]["end"], solved[key]["start"])
            direction /= np.linalg.norm(direction)
            side = outward - direction * (outward @ direction)
            if np.linalg.norm(side) < 1e-6:
                # 完全共线时先使用设计中心定义弯曲平面。只有反向折回且无偏好时才选正交基。
                hint = np.subtract(current.design.anchors()[key]["center"], solved[key]["start"])
                side = hint - direction * (hint @ direction)
                if np.linalg.norm(side) < 1e-6:
                    if direction @ outward > 0:
                        continue
                    basis = np.eye(3)[np.argmin(abs(direction))]
                    side = basis - direction * (basis @ direction)
            side /= np.linalg.norm(side)
            for t in (0.25, 0.5, 0.75, 1.0):
                angle = t * np.pi / 2
                candidate = current.design.model_copy(deep=True)
                candidate.parts[key].axis = (
                    np.cos(angle) * direction + np.sin(angle) * side
                ).tolist()
                yield candidate


def rebuild_proxy(
    plan: Record, targets: Structure, original: Placement
) -> tuple[Placement, Record]:
    """每次至多十二个纯 CPU 探针。只向独立评审提交问题更少且没有新增退步的候选。"""
    best = original
    log: Record = dict(trials=[], adopted=False)
    if original.rig["issues"] or not original.proxy.get("faults") or not plan.get("chains"):
        return best, log
    log["before"] = original.proxy
    for _ in range(3):
        prior = best
        for draft in _directions(plan, prior):
            if len(log["trials"]) >= 12:
                break
            try:
                candidate = layout_rig(plan, targets, draft)
            except ValueError as error:
                log["trials"].append(dict(rejected=str(error)[:140]))
                continue
            adopt = bool(
                not candidate.rig["issues"]
                and prefer_proxy(best.proxy, candidate.proxy)
                and prefer_proxy(original.proxy, candidate.proxy)
            )
            log["trials"].append(
                dict(score=candidate.proxy.get("score"), issues=candidate.issues(), improved=adopt)
            )
            if adopt:
                best = candidate
        if best is prior or not best.issues() or len(log["trials"]) >= 12:
            break
    if best is not original:
        log.update(
            adopted=True,
            axes={
                k: d.axis
                for k, d in best.design.parts.items()
                if d.axis != original.design.parts[k].axis
            },
        )
    return best, log
