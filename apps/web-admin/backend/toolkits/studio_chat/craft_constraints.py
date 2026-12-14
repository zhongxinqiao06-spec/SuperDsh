"""在冻结的装配图上求解多点接触。整支移动时保护节距、闭环与已有连接。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_identity import _families, identity_report
from toolkits.studio_chat.craft_inspection import guard_form, inspect_form
from toolkits.studio_chat.craft_meridian import conform_rods, seat_radial
from toolkits.studio_chat.craft_semantics import semantic_report
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_bridge import bridge_end
from toolkits.studio_chat.scene_contacts import _closest, _parts, _shell, joint_gaps
from toolkits.studio_chat.scene_geometry import expand_arrays, prepare_rest

type _Links = list[tuple[str, str]]


def _branch(spec: Record, links: _Links, group: _Links) -> set[str]:
    """取硬连接后代的传递闭包。真实阵列是一组刚体，不允许拆开、压缩或漏掉成员。"""
    _, families = _families(spec)
    moved = {a for a, _ in group}
    while extra := {a for a, b in links if b in moved} - moved:
        moved.update(extra)
    if any(b in moved for _, b in group):
        raise ValueError("接触图包含回路，无法固定父件")
    for family in families.values():
        if moved.intersection(family) and not moved.issuperset(family):
            raise ValueError("不能单移阵列的一部分")
    return moved


def _project(spec: Record, links: _Links, group: _Links, step: Record) -> Record:
    moved = _branch(spec, links, group)
    parts = _parts(spec, {k for pair in group for k in pair})
    limit = min(min(parts[a].size, parts[b].size) for a, b in group) * 0.32
    delta = np.zeros(3)
    # 当前最近点对给出一阶支撑平面。依次投影未满足的约束，曲面转向后重新查找最近点。
    # 每轮重新检查包括原来已贴合的成员，避免把阵列的断口从一端移到另一端。
    for _ in range(6):
        corrections = []
        for child, parent in group:
            vector = _closest(_shell(parts[child].faces + delta), parts[parent], 4096)
            length = float(np.linalg.norm(vector))
            if length > 1e-5:
                corrections.append((length, vector / length))
        if not corrections:
            break
        increment = np.zeros(3)
        for length, normal in sorted(corrections, key=lambda item: -item[0]):
            increment += max(0, length * 1.001 - float(increment @ normal)) * normal
        delta += increment
        if np.linalg.norm(delta) > limit:
            raise ValueError("所需刚移超出局部范围，保留原有结构")
    step.update(displacement=delta.tolist(), carried=sorted(moved))
    candidate = deepcopy(spec)
    for row in candidate["objects"]:
        if row["id"] in moved:
            row["position"] = (np.asarray(row["position"]) + delta).tolist()
    for row in candidate.get("arrays", []):
        if row["id"] + ".0.0" in moved:
            row["position"] = (np.asarray(row["position"]) + delta).tolist()
    return candidate


def _failures(report: Record) -> set[tuple[str, str, str, bool]]:
    return {(i["code"], i["id"], i.get("parent", ""), i["blocking"]) for i in report["issues"]}


def _extend_rail(spec: Record, links: _Links, group: _Links, step: Record) -> Record:
    """一排挂件超出支撑曲线时只延伸最近端，阵列和其余截面不变。"""
    parent = group[0][1]
    if len(group) < 2 or any(b != parent for _, b in group):
        raise ValueError("无共用支撑曲线")
    targets = {a for a, _ in group}
    if not any(set(ids) == targets for ids in _families(spec)[1].values()):
        raise ValueError("无完整的重复组")
    item = next((o for o in spec["objects"] if o["id"] == parent), None)
    if not item or not any(m["id"] == item["mesh"] and m["type"] == "tube" for m in spec["meshes"]):
        raise ValueError("仅允许延展单根支撑管")
    parts = _parts(spec, targets | {parent})
    gaps = joint_gaps(spec, group)
    if max(gaps) > 0.22 * parts[parent].size or min(gaps) > 1e-5:
        raise ValueError("现有接点不足或延展距离过大")
    target = group[int(np.argmax(gaps))][0]
    # 临时展开只为复用真实端盖求交，写回时保留数组对象、所有 ID 和原来的节距。
    extended = bridge_end(expand_arrays(spec), parent, target)
    candidate = {
        **spec,
        "meshes": extended["meshes"],
        "objects": extended["objects"][: len(spec["objects"])],
    }
    step["endpoint"] = target
    if max(joint_gaps(candidate, group)) > 1e-5:
        candidate = _project(candidate, links, group, step)
    return candidate


def _propose(spec: Record, links: _Links, group: _Links, step: Record, member: Record) -> Record:
    if member.get("count") == len(group) and len(group) >= 4:
        try:
            return seat_radial(spec, links, group, step)
        except ValueError as error:
            step["radialSkipped"] = str(error)[:140]
    if member.get("count") == len(group) and member.get("profile") == "rod" and len(group) >= 3:
        try:
            return conform_rods(spec, group, step)
        except ValueError as error:
            step["meridianSkipped"] = str(error)[:140]
    try:
        return _project(spec, links, group, step)
    except ValueError as error:
        if len(group) < 2:
            raise
        step["projectSkipped"] = str(error)[:140]
        step["method"] = "extend"
        return _extend_rail(spec, links, group, step)


def solve_structure(task: CreativeSession, lens: Lens, diagram: Record, main: Record) -> Record:
    """只在全表复测和双机位审图同时通过后保留候选，每次拒绝均记录原因。"""
    identity = identity_report(diagram, main)
    members = {m["id"]: m for m in diagram.get("members", [])}
    links = [(a, b) for a, b in identity["pairs"]]
    current = main
    attempts: list[Record] = []
    initial = joint_gaps(main, links)
    gaps = initial
    before: Record = {}
    report: Record = {}
    if links and not main.get("motions") and max(initial) > 1e-5:
        report = semantic_report(diagram, main)
        for link in identity["links"]:
            group = [(a, b) for a, b in link["instances"]]
            if len(attempts) >= 8:
                break
            if not any(
                (i["id"], i.get("parent")) in group and i["code"] == "gap" for i in report["issues"]
            ):
                continue
            step: Record = {"group": group, "method": "project", "changed": False}
            attempts.append(step)
            try:
                candidate = _propose(current, links, group, step, members[link["child"]])
                measured = joint_gaps(candidate, links)
                if any(n > o + 1e-5 for o, n in zip(gaps, measured, strict=True)):
                    raise ValueError("其他接缝被拉开")
                if any(measured[links.index(pair)] > 1e-5 for pair in group):
                    raise ValueError("组内接缝未全部闭合")
                if len(prepare_rest(candidate)[1].triangles) > 18500:
                    raise ValueError("主体面数超过预算")
                revised = semantic_report(diagram, candidate)
                if not _failures(revised) < _failures(report):
                    raise ValueError("未减少结构问题或引入新的问题")
                if not before:
                    before = inspect_form(main, diagram, task.reference, lens.rect)
                after = inspect_form(candidate, diagram, task.reference, lens.rect)
                if blocks := guard_form(before, after):
                    raise ValueError("、".join(blocks))
                a, b = before["silhouette"], after["silhouette"]
                if a and b and a["confidence"] >= 0.6 and b["error"] > a["error"] + 0.005:
                    raise ValueError("参考剪影拟合退化")
            except ValueError as exc:
                step["reason"] = str(exc)[:180]
                continue
            current, report, gaps = candidate, revised, measured
            step["changed"] = True
    task.save(
        "constraint-fit",
        {
            "links": links,
            "before": initial,
            "after": gaps,
            "changed": current is not main,
            "attempts": attempts,
            "motionLocked": bool(main.get("motions")),
        },
    )
    return current
