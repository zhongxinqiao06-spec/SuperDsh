"""将独立贴附的薄片根部投向母体实际截面，不移动分叉与硬锚点。"""

import numpy as np

from toolkits.studio_chat.craft_rig_design import RigDraft, sheet_ids
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record


def seat_sheets(plan: Record, targets: Structure, parts: Record, draft: RigDraft) -> list[Record]:
    """按原设计落点推导沿母轴的位置与径向方向。由粗、精模各自复测三角面距离。"""
    forms = {f.id: f for f in targets.forms}
    seats = []
    for key, parent, end in free_sheets(plan, targets):
        if (
            key not in parts
            or parent not in parts
            or draft.parts[parent].kind not in (None, "loft")
        ):
            continue
        limb, root = parts[key], parts[parent]
        xyz = np.asarray(limb[end])
        axis = np.asarray(root["end"]) - root["start"]
        length = float(np.linalg.norm(axis))
        if length < 1e-6:
            continue
        axis /= length
        # 分离轴向站位和母体局部半径，避免把 AABB 的矩形外角当成曲面。
        # 未指定挂点时继承装配前的父子局部坐标，母件被求解器整体平移不能带偏轴向站位。
        node = draft.parts[key]
        shift_parent = np.asarray(root["center"]) - draft.parts[parent].center
        origin = xyz + shift_parent
        delta = origin - root["start"]
        t = node.station or float(np.clip((delta @ axis) / length, 0, 1))
        section = np.array(forms[parent].sections)
        width = np.interp(t, section[:, 0], section[:, 1])
        center = np.array(root["start"]) + axis * t * length
        bend = np.asarray(draft.parts[parent].bend or [0, 0, 0], float)
        center += (bend - axis * (axis @ bend)) * (4 * t * (1 - t)) ** 2
        radial = np.array(node.radial, float) if node.radial is not None else origin - center
        radial -= axis * (axis @ radial)
        if np.linalg.norm(radial) < 1e-6:
            if node.radial is not None:
                raise ValueError(f"{key} radial 不能与母件主轴平行")
            continue
        # 以父件各轴的直径反求椭圆支撑点；吸附不改变子件曲率、弦长、法向。
        size = np.asarray(forms[parent].size)
        hit = center + radial * (0.5 * width / np.linalg.norm(radial / size))
        shift = hit - xyz
        if np.linalg.norm(shift) > max(size):
            if node.station:
                raise ValueError(f"{key} 与指定落点距离过大，请复查原点")
            continue
        for p in ("center", "start", "end"):
            limb[p] = (np.asarray(limb[p]) + shift).tolist()
        seats.append(dict(id=key, parent=parent, end=end, station=t, shift=shift.tolist()))
    return seats


def free_sheets(plan: Record, targets: Structure) -> list[tuple[str, str, str]]:
    """已锁定端点、分叉、承托和多端装配部件不接受自由落点。"""
    fixed = {k for b in targets.branches for k in (b.root, *b.arms)}
    fixed.update(m.get("parent") for m in plan["members"])
    fixed.update(k for s in targets.supports for k in (s.load, *s.bases))
    fixed.update(k for c in plan.get("chains", []) for k in c["parts"])
    sheets = sheet_ids(plan, targets)
    result = []
    for m in plan["members"]:
        k = m["id"]
        if k not in sheets or k in fixed or m.get("joint") != "touch" or m.get("continuous"):
            continue
        extra = [
            j
            for j in plan.get("joints", [])
            if k in (j.get("child"), j.get("parent"), j.get("via"))
        ]
        if extra and (
            len(extra) > 1 or extra[0].get("parent") != m["parent"] or extra[0].get("via")
        ):
            continue
        end = "end" if extra and extra[0].get("end") == "end" else "start"
        result.append((k, m["parent"], end))
    return result


def orient_leaves(
    plan: Record, targets: Structure, draft: RigDraft, anchors: Record
) -> list[Record]:
    """显式指向的细长侧片若沿着短边，保持三条主尺寸重排姿态，不能把跨度压成根宽。

    只对已有同轴厚度的实心薄片给出可复审提案。锁定片及斜向包络不推断本征尺寸。
    """
    result = []
    forms = {f.id: f for f in targets.forms}
    for k, _, _ in free_sheets(plan, targets):
        node = draft.parts[k]
        if node.station is None or not node.chord:
            continue
        f = forms[k]
        dims = np.array(f.size)
        thick, middle, longest = np.argsort(dims)
        if dims[longest] < 2 * dims[middle] or dims[middle] < 1.5 * dims[thick]:
            continue
        normal = np.array(f.axis, float)
        chord = np.array(node.chord, float)
        chord[thick] = 0
        if np.linalg.norm(chord) < 1e-6 or abs(chord[longest]) >= abs(chord[middle]):
            continue
        # 保持弦长和截面。不能用四个外接矩形角点拟合尖端，应用真实各站的支撑宽度。
        u = chord / np.linalg.norm(chord)
        n = np.eye(3)[thick] * np.copysign(1.0, normal[thick])
        w = np.cross(n, u)
        stations = np.array(node.outline or [[0, 1], [1, 1]])
        ts = np.r_[0.0, stations[:, 0], 1.0]
        widths = np.r_[0.0, stations[:, 1], 0.0] if node.outline else np.ones_like(ts)
        centers = np.outer(ts, u * dims[longest])
        radii = 0.5 * np.outer(widths, np.abs(w) * dims[middle] + np.abs(n) * dims[thick])
        after = (centers + radii).max(axis=0) - (centers - radii).min(axis=0)
        anchors[k]["intrinsic"] = [float(dims[i]) for i in (longest, middle, thick)]
        result.append(
            dict(id=k, before=f.size, after=after.tolist(), chord=u.tolist(), normal=n.tolist())
        )
        node.normal = f.axis = n.tolist()
        node.chord = anchors[k]["chord"] = u.tolist()
        f.size = after.tolist()
    return result


def fit_terminals(spec: Record, seats: list[Record]) -> None:
    """对已生成的独立薄片只做刚性平移，根环与真实父体三角面贴合。"""
    from toolkits.studio_chat.craft_joint_probe import Probe

    probe = Probe(spec)
    objects = {o["id"]: o for o in spec["objects"]}
    for seat in seats:
        key, parent, end = seat["id"], seat["parent"], seat["end"]
        shift = probe.vector(key, parent, end)
        if np.linalg.norm(shift) > probe.shell(key).size:
            raise ValueError(f"{key} 与母体过远，请重新设计所在截面")
        obj = objects[key]
        obj["position"] = (np.asarray(obj["position"]) + shift).tolist()


def radial_chord(radial: list[float], targets: Structure, key: str) -> list[float] | None:
    """回退候选沿根部径向在片内的投影，法向共线或无对应薄片时不生成新方向。"""
    for f in targets.forms:
        if f.id == key and f.kind == "normal":
            normal = np.array(f.axis, float)
            normal /= np.linalg.norm(normal)
            tangent = np.asarray(radial) - normal * (normal @ radial)
            if np.linalg.norm(tangent) > 1e-5:
                return (tangent / np.linalg.norm(tangent)).tolist()
    return None


def compensate_cut(spec: Record, trial: Record, plan: Record, targets: Structure) -> None:
    """焊口裁切会缩短归属于母件的实测长度。只补偿轴向自由端的亚百分比损失。

    共根点、硬端点、分支尖端、截面宽度及原始验收尺寸都不变。正式融合后仍须独立复验。
    """
    from toolkits.studio_chat.craft_joint_probe import Probe

    sheets = sheet_ids(plan, targets)
    locked = {k for j in plan.get("joints", []) for k in (j.get("child"), j.get("via"))}
    locked.update(k for c in plan.get("chains", []) for k in c["parts"])
    locked.update(k for s in targets.supports for k in (s.load, *s.bases))
    roots = {m["id"] for m in plan["members"] if m.get("joint") == "free" and not m.get("parent")}
    candidates = [
        b.root
        for b in targets.branches
        if b.fused and b.root in roots - locked and set(b.arms) <= sheets
    ]
    if not candidates:
        return
    original, joined = Probe(spec), Probe(trial)
    meshes = {m["id"]: m for m in spec["meshes"]}
    for k in candidates:
        mesh_id = original.items[k].mesh
        if sum(o["mesh"] == mesh_id for o in spec["objects"]) != 1:
            continue
        path = meshes[mesh_id]["sections"]
        a, b = np.asarray(path[0][:3]), np.asarray(path[-1][:3])
        if any(
            np.linalg.norm(np.cross(np.asarray(row[:3]) - a, b - a)) > 1e-5 for row in path[1:-1]
        ):
            continue
        vector = original.fork_center(k, "end") - original.fork_center(k, "start")
        length = float(np.linalg.norm(vector))
        if length <= 1e-7:
            continue
        axis = vector / length
        before = original.faces[k].reshape(-1, 3) @ axis
        after = joined.faces[k].reshape(-1, 3) @ axis
        gap = float(np.ptp(before) - np.ptp(after))
        if 0 < gap < length * 0.01:
            # 给世界空间单精度坐标留两个末位，避免序列化往返再次短于目标。
            epsilon = 2 * float(np.spacing(np.float32(abs(before).max())))
            path[0][:3] = (a + (a - b) * ((gap + epsilon) / length)).tolist()
