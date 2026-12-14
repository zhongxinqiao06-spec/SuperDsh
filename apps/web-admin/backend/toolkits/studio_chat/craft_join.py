"""在美术投票后求解模型显式声明的硬连接。每轮保留可复核的几何差异和回退记录。"""

from collections.abc import Callable

from toolkits.studio_chat.craft_critic import save_version
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_inspection import guard_form, inspect_form
from toolkits.studio_chat.craft_islands import bridge_layers
from toolkits.studio_chat.craft_repeat_fit import seat, series_members
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_bridge import bridge_end
from toolkits.studio_chat.scene_contacts import joint_gaps, snap_parts
from toolkits.studio_chat.scene_geometry import prepare_rest


def _follow(
    source: Record,
    proposal: Record,
    links: list[tuple[str, str]],
    root: str,
    gaps: list[float],
    measured: list[float],
) -> list[str]:
    """仅随动间隙将变大的支路。刚移其硬连接后代，整体复测失败则丢弃副本。"""
    carried = {
        child
        for (child, parent), old, new in zip(links, gaps, measured, strict=True)
        if parent == root and new > old + 1e-5
    }
    if not carried:
        return []
    while extra := {child for child, parent in links if parent in carried} - carried:
        carried.update(extra)
    objects = {o["id"]: o for o in proposal["objects"]}
    if (
        root in carried
        or not carried <= objects.keys()
        or any(".radial." in k and k.split(".radial.")[0] in carried for k in objects)
    ):
        raise ValueError("随动不得跨越闭环或阵列")
    origin = next(o for o in source["objects"] if o["id"] == root)
    delta = [b - a for a, b in zip(origin["position"], objects[root]["position"], strict=True)]
    for key in carried:
        item = objects[key]
        item["position"] = [v + d for v, d in zip(item["position"], delta, strict=True)]
    return sorted(carried)


def close_seams(
    spec: Record,
    links: list[tuple[str, str]],
    *,
    assembly: bool = False,
    veto: Callable[[Record], list[str]] | None = None,
    fixed: set[str] | None = None,
) -> tuple[Record, list[Record]]:
    """父件在前。端部延伸不能成立时，再尝试小量刚性平移。仅对当前仍有间隙的硬连接操作。"""
    current = spec
    journal: list[Record] = []
    gaps = joint_gaps(spec, links)
    for index, (child, parent) in enumerate(links):
        gap = gaps[index]
        if gap < 1e-5 or (fixed and child in fixed):
            continue
        step: Record = {"child": child, "parent": parent, "gap": round(gap, 7), "attempts": []}
        journal.append(step)
        for method in ("extend", "snap"):
            try:
                proposal = (
                    bridge_end(current, child, parent)
                    if method == "extend"
                    else snap_parts(current, [(child, parent)])
                )
                # 对已存在的连接逐对复查，不为解决当前间隙牺牲先前已经接合的零件。
                measured = joint_gaps(proposal, links)
                if measured[index] >= gap or measured[index] > 1e-5:
                    raise ValueError("目标连接仍有缝隙")
                carried = []
                if assembly and method == "snap":
                    carried = _follow(current, proposal, links, child, gaps, measured)
                    if fixed and fixed.intersection(carried):
                        raise ValueError("随动会改变重复分段的节距")
                    if carried:
                        measured = joint_gaps(proposal, links)
                if measured[index] > 1e-5 or any(
                    new > old + 1e-5 for old, new in zip(gaps, measured, strict=True)
                ):
                    raise ValueError("移动会断开已有连接或扩大其他间隙")
                if len(prepare_rest(proposal)[1].triangles) > 18500:
                    raise ValueError("连接超出主体面数预算")
                if veto and (problems := veto(proposal)):
                    raise ValueError("支路回退 " + "、".join(problems))
            except ValueError as exc:
                step["attempts"].append({"method": method, "reason": str(exc)[:180]})
                continue
            current, gaps = proposal, measured
            if carried:
                step["carried"] = carried
            step.update(method=method, after=round(gaps[index], 7))
            break
    return current, journal


def settle(task: CreativeSession, lens: Lens, plan: Record, hero: Record) -> Record:
    """投影与连接分别核验，保留原始几何、诊断及返修来源，失败不覆盖有效候选。"""
    baseline = inspect_form(hero, plan, task.reference, lens.rect)
    task.save("fit-before", baseline)
    save_version(task, "fit-source", hero)
    shape: Record = {}
    target = hero
    if (
        task.reference
        and lens.form == "organic"
        and baseline["silhouette"].get("confidence", 0) >= 0.6
    ):
        from toolkits.studio_chat.craft_bend import fit_bend

        target, shape = fit_bend(hero, task.reference, lens.rect)
    links = [(j["child"], j["parent"]) for j in baseline["joints"]]
    if not task.reference and lens.form == "assembly":
        target, info_layers = bridge_layers(target, links)
        if info_layers:
            task.save("layer-fit", info_layers)
    log: list[Record] = []
    fixed = series_members(plan, hero)

    def blockers(candidate: Record, measured: Record) -> list[str]:
        veto = guard_form(baseline, measured)
        if len(prepare_rest(candidate)[1].triangles) > 18500:
            veto.append("主体面数超出预算")
        old, new = baseline["silhouette"], measured["silhouette"]
        if old and new and old["confidence"] >= 0.6 and new["error"] > old["error"] + 0.005:
            veto.append("剪影拟合后误差上升")
        return veto

    def branch_guard(candidate: Record) -> list[str]:
        return blockers(candidate, inspect_form(candidate, plan, task.reference, lens.rect))

    # 整批接合后若关键特征受挡，基于原件按支路重放。每一步都对照同一原稿，
    # 保留已通过的独立修复，同时继续用全表检查跨支路断缝。
    attempts = [(target, False)]
    if target is not hero:
        attempts.append((hero, False))
    attempts.append((hero, True))
    for proposed, partial in attempts:
        if partial and not any("method" in step for step in log[-1]["steps"]):
            continue
        solved, steps = close_seams(
            proposed, links, assembly=True, veto=branch_guard if partial else None, fixed=fixed
        )
        info = inspect_form(solved, plan, task.reference, lens.rect)
        veto = blockers(solved, info)
        log.append(
            {"bend": proposed is not hero, "partial": partial, "steps": steps, "blockers": veto}
        )
        if not veto:
            break
    else:
        solved, info = hero, baseline
    seated = seat(task, plan, solved, rect=lens.rect)
    if seated is not solved:
        solved = seated
        info = inspect_form(solved, plan, task.reference, lens.rect)
    task.save("fit-result", info)
    task.save("fit-decision", {"changed": solved != hero, "attempts": log, "fit": shape})
    return solved
