"""将设计者给出的关节方向、末端落点和容器入口换算成同一世界坐标下的实体候选。"""

from dataclasses import dataclass
from math import cos, radians, sin, sqrt

import numpy as np

from toolkits.studio_chat.craft_articulation import chain_evidence
from toolkits.studio_chat.craft_proxy import probe_proxy
from toolkits.studio_chat.craft_rig_design import RigDraft
from toolkits.studio_chat.craft_rig_principal import project_chords
from toolkits.studio_chat.craft_rig_sheet import separate_chords, sheet_axes
from toolkits.studio_chat.craft_rig_solver import solve_rig
from toolkits.studio_chat.craft_targets import FormTarget, Structure
from toolkits.studio_chat.creative_session import Record


@dataclass
class Placement:
    """粗模、几何证据和候选验收目标不可分开采纳。"""

    design: RigDraft
    targets: Structure
    rig: Record
    proxy: Record

    def issues(self) -> list[str]:
        return [*self.rig["issues"], *self.proxy.get("issues", [])]


def _orient(f: FormTarget, direction: list[float], length: float, radius: list[float]) -> None:
    # 只在姿态改变时重投影。圆截面支撑函数给出每个轴的最大直径贡献。
    axis = np.asarray(direction, dtype=float)
    axis /= np.linalg.norm(axis)
    side = np.array([-axis[1], axis[0], 0.0])
    if np.linalg.norm(side) < 1e-8:
        side = np.array([1.0, 0.0, 0.0])
    side /= np.linalg.norm(side)
    width = 2 * np.hypot(radius[0] * side, radius[1] * np.cross(axis, side))
    f.axis = axis.tolist()
    f.size = (length * np.abs(axis) + width).tolist()


def _entries(plan: Record, forms: dict[str, FormTarget], draft: RigDraft, anchors: Record) -> None:
    # 入口是口沿截面中心。先用设计尺寸给出刚体初解，偏心壳及弯曲段仍由三角面复验。
    for row in plan["members"]:
        pose = row.get("insertPose")
        if not pose or row["joint"] != "insert":
            continue
        k, parent = row["id"], row["parent"]
        f, shell = forms[k], forms[parent]
        vessel = draft.parts[parent]
        if f.kind != "long" or not vessel.ends:
            continue
        if draft.parts[k].axis is not None:
            f.axis = list(draft.parts[k].axis or f.axis)
        axis = np.array(f.axis, dtype=float)
        axis /= np.linalg.norm(axis)
        if abs(axis[1]) < 1e-6:
            raise ValueError(f"{k} 主轴与口沿平行，无法求插入深度")
        if axis[1] < 0:
            axis = -axis
        if pose.get("tilt"):
            low, high = pose["tilt"]
            angle = float(np.degrees(np.arccos(np.clip(axis[1], 0, 1))))
            if not low <= angle <= high:
                flat = float(np.linalg.norm(axis[[0, 2]]))
                if flat < 1e-8:
                    raise ValueError(f"{k} 必须指定水平朝向以落实倾角")
                bound = radians(min(max(angle, low), high))
                axis[[0, 2]] *= sin(bound) / flat
                axis[1] = cos(bound)
                f.axis = (np.sign(f.axis[1]) * axis).tolist()
        # 当倾斜的长杆只给出局部宽度时，禁止将杆截短到三维包络的最窄边。
        size = np.array(f.size)
        radius = anchors[k].get("radius", [float(size[0]) / 2, float(size[2]) / 2])
        if size[1] > max(size[0], size[2]) and (
            "radius" in anchors[k] or np.any(abs(axis) * size[1] > size + 1e-6)
        ):
            if abs(axis[1]) < max(abs(axis[0]), abs(axis[2])):
                raise ValueError(f"{k} 倾斜后的高度与原轴向长度冲突，须重审世界包络")
            length = float(size[1])
            _orient(f, (np.sign(f.axis[1]) * axis).tolist(), length, radius)
            anchors[k]["radius"] = radius
        else:
            length = float(
                min(s / abs(a) for s, a in zip(size, axis, strict=True) if abs(a) > 1e-8)
            )
        anchors[k]["length"] = length
        if pose.get("offset") is None:
            continue
        assert vessel.wall is not None and vessel.bottom is not None
        h = shell.size[1]
        start, stop = pose["depth"]
        limit = min(1 - vessel.bottom, length * abs(axis[1]) / h)
        if limit <= start:
            raise ValueError(f"{k} 的插入深度与底壁或外露长度冲突")
        depth = (start + min(stop, limit)) * 0.5 * h
        half = np.asarray(shell.size)[[0, 2]] * 0.5
        radial = half * (vessel.ends[1] - vessel.wall)
        lip = np.array(anchors[parent]["center"], dtype=float)
        lip[1] += h * 0.5
        lip[[0, 2]] += half * np.array(vessel.offset or [0, 0]) * 0.5 + radial * np.array(
            pose["offset"]
        )
        lower_extent = min(radius) * sqrt(max(0, 1 - axis[1] ** 2))
        center = lip + axis * (length * 0.5 - (depth - lower_extent) / axis[1])
        delta = center - anchors[k]["center"]
        anchors[k]["center"] = center.tolist()
        # 显式从属物只随所在组平移一次，避免将整组拉回模型未校准的画板位置。
        group = {k}
        for child in plan["members"]:
            if child.get("parent") in group and child["joint"] == "touch":
                name = child["id"]
                group.add(name)
                if not ({"start", "end"} & anchors[name].keys()):
                    anchors[name]["center"] = (np.array(anchors[name]["center"]) + delta).tolist()


def layout_rig(plan: Record, targets: Structure, draft: RigDraft) -> Placement:
    """保留预检原件，逐次求解候选。新轴或新截面必须交还独立审核。"""
    draft.bind(plan, targets)
    draft = draft.model_copy(deep=True)
    proposal = targets.model_copy(deep=True)
    forms = {f.id: f for f in proposal.forms}
    anchors = draft.anchors()
    for k, node in draft.parts.items():
        if node.extent:
            forms[k].size = list(node.extent)
        if node.contour:
            updated = FormTarget.model_validate({**forms[k].model_dump(), "sections": node.contour})
            forms[k].sections = updated.sections
        if node.normal:
            forms[k].axis = list(node.normal)
        if node.kind == "sphere":
            # 解析椭球的截面由设计者的实体类型唯一确定，不能一边生成球一边验等粗圆柱。
            f = forms[k]
            if any(abs(w * w - 4 * t * (1 - t)) > 1e-7 for t, w in f.sections):
                f.sections = FormTarget.model_validate(
                    {**f.model_dump(), "sections": "ellipsoid"}
                ).sections
    paths = chain_evidence(plan, targets)
    if paths["issues"]:
        raise ValueError(paths["issues"][0]["reason"])
    for path in paths["chains"]:
        for k, axis, length in zip(path["parts"], path["axes"], path["lengths"], strict=True):
            action = draft.parts[k]
            direction = np.asarray(action.axis or axis, dtype=float)
            direction /= np.linalg.norm(direction)
            if np.linalg.norm(direction - axis) < 1e-7:
                continue
            # 刚性转动复用原长轴的两个横向跨度，不能用姿态变化改变轴长。
            f = forms[k]
            transverse = [d for i, d in enumerate(f.size) if i != int(np.argmax(np.abs(axis)))]
            radius = action.radius or [d / 2 for d in transverse]
            anchors[k]["radius"] = radius
            _orient(f, direction.tolist(), length, radius)
    _entries(plan, forms, draft, anchors)
    proposal = Structure.model_validate(proposal.model_dump())
    from toolkits.studio_chat.craft_sheet_contact import orient_leaves

    leaves = orient_leaves(plan, proposal, draft, anchors)
    # 反插投影会同时修订厚度轴，后续终验必须引用经过校验的新实例。
    forms = {f.id: f for f in proposal.forms}
    # 保留原始草案供对照，修改后将实际采用的展开轴和弦向交回独立审查。
    projected = project_chords(proposal, anchors)
    for event in projected:
        if "sheet" in event:
            draft.parts[event["sheet"]].normal = event["normal"]
        if "id" in event:
            draft.parts[event["id"]].chord = event["chord"]
    original = dict(anchors)
    solved = sheet_axes(plan, proposal, anchors)
    corrections = separate_chords(proposal, solved, anchors, original)
    bends = []
    for f in proposal.forms:
        node = draft.parts[f.id]
        if f.kind != "normal" or not node.bend or "length" not in anchors[f.id]:
            continue
        # 已用整个法向厚度的薄片没有剩余空间供中心线再次隆起。
        # 只裁切法向分量，保留面内弧度。斜面按三维包络在法向的支撑宽度计算余量。
        n = np.asarray(f.axis, dtype=float)
        n /= np.linalg.norm(n)
        depth = 2 * anchors[f.id]["radius"][1]
        room = max(0.0, float(abs(n) @ f.size) - depth) * 0.5
        bend = np.asarray(node.bend)
        component = float(n @ bend)
        if abs(component) > room + 1e-5:
            before = node.bend
            node.bend = (bend - n * (component - np.clip(component, -room, room))).tolist()
            bends.append(dict(id=f.id, before=before, bend=node.bend, normalAllowance=room))
    solution = solve_rig(plan, solved, anchors)
    if leaves:
        solution["leafRotations"] = leaves
    if bends:
        solution["bendCorrections"] = bends
    if projected:
        solution["axisCorrections"] = projected
    if corrections:
        solution["chordCorrections"] = corrections
        for item in corrections:
            draft.parts[item["id"]].chord = item["chord"]
    if not solution["parts"]:
        return Placement(draft, proposal, solution, {})
    # 双端 IK 可能进一步改变局部方向。按已解端点重建姿态，不覆盖显式折角或尺寸要求。
    for chain in solution["chains"]:
        for k, length, delta in zip(
            chain["parts"], chain["lengths"], chain["axisDeviation"], strict=True
        ):
            if delta > 1e-5:
                part = solution["parts"][k]
                _orient(
                    forms[k],
                    (np.array(part["end"]) - part["start"]).tolist(),
                    length,
                    part["radius"],
                )
    result = Structure.model_validate(
        dict(
            forms=[f.model_dump() for f in forms.values()],
            branches=proposal.model_dump()["branches"],
            supports=proposal.model_dump()["supports"],
        )
    )
    from toolkits.studio_chat.craft_sheet_contact import seat_sheets

    seats = seat_sheets(plan, result, solution["parts"], draft)
    if seats:
        solution["sheetSeats"] = seats
    proxy = probe_proxy(plan, result, solution["parts"])
    return Placement(draft, result, solution, proxy)
