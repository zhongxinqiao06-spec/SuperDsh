"""从参考轮廓求长轴变形，对分叉的共根邻域施加同一刚体位移，保留贴片宽长比。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.craft_bend import _Field, _fit
from toolkits.studio_chat.craft_reference import contour_window
from toolkits.studio_chat.craft_sheet_contact import fit_terminals, free_sheets
from toolkits.studio_chat.craft_silhouette import silhouette
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest
from toolkits.studio_chat.scene_raster import project


def _align(
    spec: Record,
    key: str,
    arms: list[str],
    seats: list[Record],
    field: _Field,
    weight: float,
    shrink: float,
) -> Record:
    """只变形一根长主轴。分叉附近三圈与分枝同移，贴片只等比缩放并回投到新表面。"""
    result = deepcopy(spec)
    items = {obj["id"]: obj for obj in result["objects"]}
    main = items[key]
    mesh = next(m for m in result["meshes"] if m["id"] == main["mesh"])
    if mesh["type"] != "loft" or not mesh.get("axis") or len(mesh["sections"]) < 8:
        raise ValueError("没有可重建的连续主轴")
    rows = np.asarray(mesh["sections"], float)
    origin = np.asarray(main["position"])
    rotation = _rotation(main.get("rotation", [0, 0, 0])).astype(float)
    scale = np.asarray(main.get("scale", [1, 1, 1]))
    world = origin + (rows[:, :3] * scale) @ rotation.T
    if np.ptp(field.screen(world)[0][:, 0]) < 0.45 * np.ptp(field.x):
        raise ValueError("主轴投影不足")
    positions, factors = field.warp(world, weight, shrink)
    # 刚性邻域跟随最后一个完整环，避免将末端的插值噪声折成尖角。
    delta = positions[-3] - world[-3]
    positions[-3:] = world[-3:] + delta
    factors[-3:] = factors[-3]
    rows[:, :3] = (positions - origin) @ rotation / scale
    rows[:, 3:] *= factors[:, None]
    mesh["sections"] = rows.tolist()
    for arm in arms:
        items[arm]["position"] = (np.array(items[arm]["position"]) + delta).tolist()
    from toolkits.studio_chat.craft_joint_probe import Probe

    previous = Probe(spec)
    current = Probe(result)
    orig = np.ptp(previous.faces[key].reshape(-1, 3), axis=0)
    moved = np.ptp(current.faces[key].reshape(-1, 3), axis=0)
    ratio = float(moved[1 - field.axis] / orig[1 - field.axis])
    # 深向尺度由实际世界横宽决定，不能把主视压缩重复施加到两条半轴。
    tangent = world[-1] - world[0]
    tangent = tangent / np.linalg.norm(tangent)
    side = rotation @ (np.asarray(mesh["axis"]) * scale)
    side = side - tangent * (side @ tangent)
    if np.linalg.norm(side) < 1e-6:
        raise ValueError("主截面初始方向与主轴共线")
    side = side / np.linalg.norm(side)
    index = 3 if abs(side[2]) > abs(np.cross(side, tangent)[2]) else 4
    rows[:, index] *= ratio / factors
    mesh["sections"] = rows.tolist()
    for seat in seats:
        obj = items[seat["id"]]
        obj["scale"] = (np.asarray(obj.get("scale", [1, 1, 1])) * ratio).tolist()
        p0 = np.asarray(obj["position"], float)
        obj["position"] = field.warp(p0[None, :], weight, shrink)[0][0].tolist()
    fit_terminals(result, seats)
    return result


def fit_fork_reference(
    spec: Record,
    reference: bytes,
    rect: list[float],
    plan: Record,
    targets: Structure,
    book: Record,
) -> tuple[Record, Record]:
    """仅为一根自由长轴和其分叉、侧片试算姿态。原始网格、零件归属、比例与审核目标只读。"""
    from toolkits.studio_chat.craft_branch_surface import _guard
    from toolkits.studio_chat.craft_core_check import measure_core
    from toolkits.studio_chat.craft_measures import verify_measures

    audit: Record = dict(changed=False, trials=[])
    if (
        not reference
        or len(spec.get("forks", [])) != 1
        or len(targets.branches) != 1
        or targets.supports
        or any(plan.get(k) for k in ("chains", "joints"))
        or any(spec.get(k) for k in ("arrays", "motions", "seams"))
    ):
        return spec, audit
    branch = targets.branches[0]
    seats = [
        dict(id=k, parent=v, end=e) for k, v, e in free_sheets(plan, targets) if v == branch.root
    ]
    wanted = {branch.root, *branch.arms, *(r["id"] for r in seats)}
    if (
        not branch.fused
        or not seats
        or wanted != {o["id"] for o in spec["objects"]}
        or len(wanted) != len({o["mesh"] for o in spec["objects"]})
    ):
        return spec, audit
    if not any(
        m["id"] == branch.root and m.get("joint") == "free" and not m.get("parent")
        for m in plan["members"]
    ):
        return spec, audit
    window = contour_window(reference, rect)
    ref = silhouette(reference, window, spec, solid=True)
    if not ref or ref["confidence"] < 0.62:
        return spec, audit
    field = _fit(project(*prepare_rest({**spec, "width": 600, "height": 350, "samples": 1})), ref)
    if field is None:
        return spec, audit
    before = measure_core(spec, plan, targets)
    audit.update(
        before=ref["error"], after=ref["error"], confidence=ref["confidence"], window=window
    )
    if before["issues"]:
        return spec, audit
    # 从完整位移开始，无法通过所有检查才折半回溯。只收下有实际剪影改善的第一份合格候选。
    for weight in (1.0, 0.5, 0.25):
        row: Record = {"weight": weight}
        audit["trials"].append(row)
        try:
            free = _align(
                {**spec, "forks": []}, branch.root, branch.arms, seats, field, weight, weight
            )
            joined = {**free, "forks": deepcopy(spec["forks"])}
            data = measure_core(joined, plan, targets)
            _guard(measure_core(free, plan, targets), data, targets)
            if before["identity"] != data["identity"] or before["core"] != data["core"]:
                raise ValueError("修订导致零件身份变化")
            issues = data["issues"] + verify_measures(book, data["forms"])["issues"]
            if issues:
                row["issues"] = issues[:3]
                continue
            sample = silhouette(reference, window, joined, solid=True)
            if not sample:
                continue
            row.update(error=sample["error"], areaRatio=sample["areaRatio"])
            if sample["error"] < ref["error"] - 0.003:
                audit.update(changed=True, after=sample["error"])
                return joined, audit
        except (KeyError, IndexError, TypeError, ValueError, ArithmeticError) as exc:
            row["rejected"] = str(exc)[:200]
    return spec, audit
