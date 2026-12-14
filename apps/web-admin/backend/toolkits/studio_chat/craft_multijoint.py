"""多点装配的事务式求解。新增推断与原设计分账，任何旧接缝扩大时回退。"""

from toolkits.studio_chat.craft_constraints import _project
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_identity import _families, identity_report
from toolkits.studio_chat.craft_inspection import guard_form, inspect_form
from toolkits.studio_chat.craft_joint_fit import fit_ends, incline_row, spread_columns
from toolkits.studio_chat.craft_joint_probe import joint_regressions, joint_report
from toolkits.studio_chat.craft_semantics import semantic_report
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import joint_gaps
from toolkits.studio_chat.scene_geometry import prepare_rest

__all__ = ["joint_regressions", "joint_report", "solve_multi"]


def _tasks(
    spec: Record, links: list[tuple[str, str]], gaps: list[float], extra: Record
) -> list[Record]:
    """按实际编译的阵列分区，不根据模型命名或数据表中的第一项推断整组身份。"""
    _, families = _families(spec)
    arrays = {a["id"] for a in spec.get("arrays", [])}
    repeated = {key for members in families.values() for key in members}
    explicit: dict[str, list[tuple[str, str]]] = {}
    incomplete: set[str] = set()
    for row in extra["contacts"]:
        if row["source"] != "plan":
            continue
        explicit.setdefault(row["child"], []).append((row["parent"], row["end"]))
        if not row["satisfied"]:
            incomplete.add(row["child"])
    pending = {(a, b) for (a, b), v in zip(links, gaps, strict=True) if v > 1e-5}
    pairs = set(links) | {(r["child"], r["parent"]) for r in extra["contacts"]}
    jobs: list[Record] = []
    for key in explicit:
        if key in incomplete and key not in repeated:
            jobs.append(dict(method="ends", key=key, targets=explicit[key]))
            if all(end in ("body", "auto") for _, end in explicit[key]):
                jobs.append(
                    dict(method="group", key=key, group=[(key, p) for p, _ in explicit[key]])
                )
    for root, keys in families.items():
        members = set(keys)
        if len(keys) < 3:
            continue
        for parent in sorted({b for a, b in pairs if a in members}):
            group = [(k, parent) for k in keys]
            if not set(group) <= pairs:
                continue
            unresolved = bool(set(group) & pending or members & incomplete)
            if root in arrays:
                if unresolved:
                    jobs.append(dict(method="incline", key=root, parent=parent, group=group))
            else:
                for upper in sorted({a for a, b in pairs if b in members and a != parent}):
                    if all((upper, k) in pairs for k in keys) and (
                        unresolved
                        or any(
                            not r["satisfied"] and r["child"] == upper and r["parent"] in members
                            for r in extra["contacts"]
                        )
                    ):
                        jobs.append(
                            dict(
                                method="spread",
                                key=root,
                                keys=keys,
                                parent=parent,
                                top=upper,
                                group=group,
                            )
                        )
            if unresolved:
                jobs.append(dict(method="group", key=root, parent=parent, group=group))
    for key, parent in links:
        if (key, parent) in pending and key not in repeated and key not in explicit:
            jobs.append(dict(method="ends", key=key, targets=[(parent, "auto")]))
    return jobs


def _proposal(spec: Record, links: list[tuple[str, str]], note: Record) -> Record:
    key = note["key"]
    if note["method"] == "ends":
        return fit_ends(spec, key, note["targets"], note)
    if note["method"] == "incline":
        return incline_row(spec, key, note["parent"], note)
    if note["method"] == "spread":
        return spread_columns(spec, note["keys"], note["parent"], note["top"], note)
    return _project(spec, links, note["group"], note)


def _semantic_veto(old: Record, new: Record) -> bool:
    prior = {(r["code"], r["id"], r.get("parent")): r for r in old["issues"]}
    for r in new["issues"]:
        original = prior.get((r["code"], r["id"], r.get("parent")))
        if not original or (r["blocking"] and not original["blocking"]):
            return True
        if any(r.get(k, 0) > original.get(k, 0) + 0.0001 for k in ("relative", "distance")):
            return True
    return False


def solve_multi(task: CreativeSession, lens: Lens, diagram: Record, main: Record) -> Record:
    """对每组假设分别求解并重新编译；通过全量接缝、结构语义和双机位检查才采用。"""
    identity = identity_report(diagram, main)
    links = [(a, b) for a, b in identity["pairs"]]
    original = joint_gaps(main, links)
    first = joint_report(diagram, main)
    current, extra, gaps = main, first, original
    before: Record = {}
    semantic: Record = {}
    log: list[Record] = []
    jobs = [] if main.get("motions") else _tasks(main, links, gaps, extra)
    for note in jobs[:12]:
        note.update(changed=False)
        log.append(note)
        try:
            candidate = _proposal(current, links, note)
            if len(prepare_rest(candidate)[1].triangles) > 18500:
                raise ValueError("三角面预算不足")
            if identity_report(diagram, candidate)["pairs"] != identity["pairs"]:
                raise ValueError("冻结的装配关系丢失")
            measured = joint_gaps(candidate, links)
            if any(n > o + 1e-5 for o, n in zip(gaps, measured, strict=True)):
                raise ValueError("原有硬连接扩大")
            if any(measured[links.index(p)] > 1e-5 for p in note.get("group", []) if p in links):
                raise ValueError("阵列未能整组接合")
            checked = joint_report(diagram, candidate)
            if note["method"] == "spread" and any(
                r["child"] == note["top"] and r["parent"] in note["keys"] and not r["satisfied"]
                for r in checked["contacts"]
            ):
                raise ValueError("上支撑未能与全部立柱接合")
            if reasons := joint_regressions(extra, checked):
                raise ValueError("、".join(reasons))
            closed = sum(n <= 1e-5 < o for o, n in zip(gaps, measured, strict=True))
            solved = len(extra["issues"]) - len(checked["issues"])
            if closed <= 0 and solved <= 0:
                raise ValueError("没有新增已验证的实际接触")
            if not semantic:
                semantic = semantic_report(diagram, current)
            revised = semantic_report(diagram, candidate)
            if _semantic_veto(semantic, revised):
                raise ValueError("引入或加深其他装配问题")
            if not before:
                before = inspect_form(main, diagram, task.reference, lens.rect)
            after = inspect_form(candidate, diagram, task.reference, lens.rect)
            if blocks := guard_form(before, after):
                raise ValueError("、".join(blocks))
            a, b = before["silhouette"], after["silhouette"]
            if a and a["confidence"] >= 0.6 and (not b or b["error"] > a["error"] + 0.003):
                raise ValueError("参考图轮廓拟合恶化")
        except ValueError as error:
            note["reason"] = str(error)[:180]
            continue
        current, gaps, extra, semantic = candidate, measured, checked, revised
        note.update(changed=True, closed=closed, solved=solved)
    task.save(
        "multi-fit",
        dict(
            changed=current is not main,
            links=links,
            before=first,
            after=extra,
            gapsBefore=original,
            gapsAfter=gaps,
            attempts=log,
            motionLocked=bool(main.get("motions")),
            deferred=len(jobs) - len(log),
        ),
    )
    return current
