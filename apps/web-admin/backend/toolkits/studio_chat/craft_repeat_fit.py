"""对同一设计关系的重复实体整体求解，避免独立吸附把阵列压成一块。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_inspection import guard_form, inspect_form
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import _closest, _parts, joint_gaps
from toolkits.studio_chat.scene_geometry import _rotation


def _groups(plan: Record, spec: Record) -> list[list[tuple[str, str]]]:
    groups = []
    for link in identity_report(plan, spec)["links"]:
        batch = [(a, b) for a, b in link["instances"]]
        if len(batch) >= 3 and len({b for a, b in batch}) == 1:
            groups.append(batch)
    return groups


def _series(spec: Record, ids: set[str]) -> tuple[list[str], int, float] | None:
    """仅识别具有相同姿态、薄轴与阵列方向一致的等距叠片，不根据名称猜测用途。"""
    objects = [o for o in spec["objects"] if o["id"] in ids]
    if len(objects) != len(ids) or len({o["mesh"] for o in objects}) != 1:
        return None
    mesh = next(m for m in spec["meshes"] if m["id"] == objects[0]["mesh"])
    if mesh["type"] != "box":
        return None
    angles = [o.get("rotation", [0, 0, 0]) for o in objects]
    scales = np.array([o.get("scale", [1, 1, 1]) for o in objects])
    dim = int(np.argmin(scales[0]))
    if not np.allclose(angles, angles[0]) or not np.all(
        scales[:, dim] <= 0.35 * np.delete(scales, dim, axis=1).min(axis=1)
    ):
        return None
    centers = np.array([o["position"] for o in objects]) @ _rotation(angles[0])
    order = np.argsort(centers[:, dim])
    steps = np.diff(centers[order, dim])
    step = float(np.median(steps))
    if (
        step <= 1e-5
        or not np.allclose(steps, step, rtol=0.02)
        or np.ptp(np.delete(centers, dim, axis=1), axis=0).max() > 0.02 * step
    ):
        return None
    return [objects[i]["id"] for i in order], dim, step


def series_members(plan: Record, spec: Record) -> set[str]:
    """设计上同属一件的线性分段须保留原始节距，不可逐个吸到共同父件。"""
    fixed: set[str] = set()
    for group in _groups(plan, spec):
        ids = {key for key, _ in group}
        if _series(spec, ids):
            fixed.update(ids)
    return fixed


def _stack(spec: Record, series: tuple[list[str], int, float], log: Record) -> Record:
    """只填补相邻薄片之间的小缝，固定所有中心、截面与朝向。仍按原计划另行复测父件距离。"""
    order, axis, step = series
    adjacent = list(zip(order[:-1], order[1:], strict=True))
    before = joint_gaps(spec, adjacent)
    log.update(method="stack", pitch=step, adjacentBefore=before)
    if max(before) <= 1e-5:
        raise ValueError("等距分段已连接")
    candidate = deepcopy(spec)
    for obj in candidate["objects"]:
        if obj["id"] not in order:
            continue
        width = obj["scale"][axis]
        if step > 2.25 * width or width > 1.05 * step:
            raise ValueError("节距与厚度偏差过大，不能视作连续分段")
        obj["scale"][axis] = max(width, step * 1.0001)
    after = joint_gaps(candidate, adjacent)
    log["adjacentAfter"] = after
    if max(after) > 1e-5:
        raise ValueError("相邻分段复测仍有间隙")
    return candidate


def _axial(spec: Record, group: list[tuple[str, str]], log: Record) -> Record:
    """沿旋转支撑件的局部轴求一个刚性平移量，整圈保持完全不动，任一成员失配即拒绝。"""
    parent = group[0][1]
    ids = {k for k, _ in group}
    objects = {o["id"]: o for o in spec["objects"]}
    roots = {k.split(".radial.")[0] for k in ids}
    if len(roots) != 1 or not ids <= objects.keys() or parent not in objects:
        raise ValueError("不满足完整环形阵列条件")
    root = next(iter(roots))
    family = {k for k in objects if k == root or k.startswith(root + ".radial.")}
    support = objects[parent]
    shape = next(m for m in spec["meshes"] if m["id"] == support["mesh"])
    if (
        family != ids
        or root not in ids
        or len({objects[k]["mesh"] for k in ids}) != 1
        or shape["type"] not in {"lathe", "cylinder", "cone"}
        or ".radial." in parent
        or any(k.startswith(parent + ".radial.") for k in objects)
    ):
        raise ValueError("阵列不完整或支撑件不能独立轴向移动")
    axis = _rotation(support.get("rotation", [0, 0, 0]))[:, 1].astype(np.float64)
    candidate = deepcopy(spec)
    target = next(o for o in candidate["objects"] if o["id"] == parent)
    log.update(method="axial", displacement=[])
    total = 0.0
    for _ in range(4):
        parts = _parts(candidate, ids | {parent})
        # 最短向量在局部接触平面法向上的投影给出刚移步长。曲面法向会变，必须迭代复测。
        vectors = np.array([_closest(parts[parent], parts[k], 4096) for k in sorted(ids)])
        distances = np.linalg.norm(vectors, axis=1)
        if np.max(distances) <= 1e-5:
            break
        if not total and np.min(distances) < 1e-5:
            raise ValueError("局部成员已接合，拒绝牵动全组")
        active = distances > 1e-5
        projection = vectors[active] @ axis
        if np.min(np.abs(projection) / distances[active]) < 0.4 or (
            np.min(projection) < 0 < np.max(projection)
        ):
            raise ValueError("各接触方向无法共同轴向求解")
        travel = float(max(distances[active] ** 2 / projection, key=abs))
        total += travel * 1.001
        if abs(total) > 0.4 * min(part.size for part in parts.values()):
            raise ValueError("支撑件位移过大")
        target["position"] = (np.array(support["position"]) + total * axis).tolist()
        log["displacement"].append(total)
    if not total or max(joint_gaps(candidate, group)) > 1e-5:
        raise ValueError("全组未能同时接合")
    return candidate


def _move_ring(spec: Record, fitted: Record, plan: Record, ids: set[str], parent: str) -> Record:
    """支撑件不能动时，反向移动已声明数量的完整阵列。保留环上各件的相位、姿态和间距。"""
    identity = identity_report(plan, spec)
    counts = {m["id"]: m.get("count") for m in plan.get("members", [])}
    if not any(
        set(m["instances"]) == ids and counts.get(m["id"]) == len(ids) for m in identity["members"]
    ):
        raise ValueError("设计未确认整个重复组的成员数量")
    if any(a in ids or b in ids for a, b in identity["pairs"] if b != parent):
        raise ValueError("重复组连接到其他组件，不可独立移动")

    def position(scene: Record) -> np.ndarray:
        return np.asarray(next(o["position"] for o in scene["objects"] if o["id"] == parent))

    delta = position(spec) - position(fitted)
    alternative = deepcopy(spec)
    for item in alternative["objects"]:
        if item["id"] in ids:
            item["position"] = (np.asarray(item["position"]) + delta).tolist()
    if max(joint_gaps(alternative, [(key, parent) for key in sorted(ids)])) > 1e-5:
        raise ValueError("重复组模型移动后仍未能接合")
    return alternative


def seat(
    task: CreativeSession, plan: Record, hero: Record, *, rect: list[float] | None = None
) -> Record:
    """对明确重复的硬连接进行保形修复，拒绝以其他接缝、关键件或可信轮廓退化换取改善。"""
    attempts: list[Record] = []
    current = hero
    groups = _groups(plan, hero)
    links = [(a, b) for a, b in identity_report(plan, hero)["pairs"]]
    for group in groups:
        ids = {a for a, b in group}
        note: Record = {"parent": group[0][1], "members": sorted(ids), "changed": False}
        attempts.append(note)
        try:
            series = _series(current, ids)
            if series:
                candidate = _stack(current, series, note)
            else:
                candidate = _axial(current, group, note)
            old, new = joint_gaps(current, links), joint_gaps(candidate, links)
            if not series and any(y > x + 1e-5 for x, y in zip(old, new, strict=True)):
                candidate = _move_ring(current, candidate, plan, ids, group[0][1])
                new = joint_gaps(candidate, links)
                note["method"] = "group"
            if any(y > x + 1e-5 for x, y in zip(old, new, strict=True)):
                raise ValueError("存在被拉远的其他已声明接缝")
            before = inspect_form(current, plan, task.reference, rect or [])
            after = inspect_form(candidate, plan, task.reference, rect or [])
            blocks = guard_form(before, after)
            if blocks:
                raise ValueError("、".join(blocks))
        except ValueError as exc:
            note["reason"] = str(exc)[:200]
            continue
        note.update(changed=True, before=old, after=new)
        current = candidate
    task.save("repeat-fit", {"changed": current is not hero, "attempts": attempts})
    return current
