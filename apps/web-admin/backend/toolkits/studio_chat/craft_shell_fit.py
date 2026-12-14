"""处理独立插入和口外附件。对完整子装配做刚体变换，不改尺寸、轮廓、身份或接缝。"""

from copy import deepcopy
from dataclasses import dataclass

import numpy as np

from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_insert import Insertion, insert_evidence
from toolkits.studio_chat.craft_insert_pose import (
    Move,
    entry_center,
    full_height,
    measure_pose,
    tilt_correction,
)
from toolkits.studio_chat.craft_rig_geometry import separation
from toolkits.studio_chat.craft_shell_clearance import Cavity, Coordinates, inspect_cavity
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import prepare_rest

type _Bounds = tuple[Coordinates, Coordinates]
type _Moves = dict[str, Move]


def _closest(normals: Coordinates, bounds: Coordinates) -> Coordinates | None:
    """二维凸可行域到原点的最短位移，只可能在原点、边的垂足或两条约束线的交点。"""
    if np.all(bounds >= 0):
        return np.zeros(2)
    first, second = np.triu_indices(len(normals), 1)
    x, y = normals.T
    det = x[first] * y[second] - x[second] * y[first]
    valid = np.abs(det) > 1e-9
    a, b = first[valid], second[valid]
    crossings = (
        np.column_stack(
            (
                bounds[a] * y[b] - bounds[b] * y[a],
                x[a] * bounds[b] - x[b] * bounds[a],
            )
        )
        / det[valid, None]
    )
    candidates = np.vstack((normals * bounds[:, None], crossings))
    feasible = candidates[
        (np.einsum("ij,kj->ik", candidates, normals) <= bounds + 1e-10).all(axis=1)
    ]
    if not len(feasible):
        return None
    return feasible[np.argmin(np.linalg.norm(feasible, axis=1))]


def _separate(a: _Bounds, b: _Bounds, tol: float) -> bool:
    """投影包络分离是充分条件，无法证明时保守拒绝，不能声称相交。"""
    return bool(np.any((a[0] > b[1] + tol) | (b[0] > a[1] + tol)))


def _spatial_gap(a: Coordinates, b: Coordinates) -> float:
    """主轴仅用于选择候选分离平面。正间隙必须由两侧全部三角顶点在同一世界轴上证明。"""
    segments = []
    for vertices in (a, b):
        origin = vertices.mean(axis=0)
        cloud = vertices - origin
        axis = np.linalg.eigh(cloud.T @ cloud)[1][:, -1]
        span = cloud @ axis
        if np.ptp(span) <= 1e-10:
            return 0.0
        segments.append(origin + np.array([span.min(), span.max()])[:, None] * axis)
    _, normal = separation(segments[0], segments[1])
    left, right = a @ normal, b @ normal
    return float(max(left.min() - right.max(), right.min() - left.max()))


def _avoid(
    directions: Coordinates,
    bounds: Coordinates,
    limits: _Bounds,
    blockers: list[_Bounds],
    pad: float,
) -> Coordinates | None:
    """对每个已安放的插入段选一个分离平面。后续位移仍需满足已选平面。"""
    delta = _closest(directions, bounds)
    if delta is None or not blockers:
        return delta
    normals = directions
    choices = np.vstack((directions, -directions))
    tangent = choices[:, ::-1] * [-1, 1]
    low, high = limits
    for other in blockers:
        # 候选半空间 choices·x >= offsets。在分离边界上作一维区间求交，
        # 避免反复调用二维求解器或只试一个可能被内壁堵住的方向。
        offsets = np.r_[other[1] + pad - low, high + pad - other[0]]
        slack = choices @ delta - offsets
        i = int(np.argmax(slack))
        if slack[i] < 0:
            origin = choices * offsets[:, None]
            available = bounds - origin @ normals.T
            slope = tangent @ normals.T
            parallel = np.abs(slope) < 1e-10
            cuts = np.divide(available, slope, out=np.zeros_like(slope), where=~parallel)
            left = np.where(slope < -1e-10, cuts, -np.inf).max(axis=1)
            right = np.where(slope > 1e-10, cuts, np.inf).min(axis=1)
            valid = (left <= right) & ~np.any(parallel & (available < -1e-10), axis=1)
            if not valid.any():
                return None
            options = origin + tangent * np.clip(0, left, right)[:, None]
            i = int(np.argmin(np.where(valid, np.linalg.norm(options, axis=1), np.inf)))
            delta = options[i]
        normals = np.vstack((normals, -choices[i]))
        bounds = np.r_[bounds, -offsets[i]]
    return delta


@dataclass(frozen=True)
class _Insert:
    parts: dict[str, Coordinates]
    outside: dict[str, Coordinates]
    pose: Insertion | None
    design_axis: list[float] | None

    def measure(
        self,
        shell: Cavity,
        occupied: dict[str, _Bounds],
        boxes: dict[str, _Bounds],
        solids: dict[str, Coordinates],
        row: Record,
    ) -> list[str]:
        issues: list[str] = []
        floor, lip = shell.heights[[0, -1]]
        tol = shell.tolerance
        for key, body in self.parts.items():
            y = body[:, :, 1]
            values: Record = {
                "id": key,
                "floorGap": float((y.min() - floor) * shell.world[1, 1]),
                "insertion": float((lip - y.min()) * shell.world[1, 1]),
                "exposure": float((y.max() - lip) * shell.world[1, 1]),
            }
            row["inserts"].append(values)
            if self.pose is not None:
                issues.extend(measure_pose(shell, body, self.pose, values))
                if (
                    self.pose.tilt
                    and self.pose.tilt[0] > 1e-4 + values["observed"].get("tilt", 90)
                    and self.design_axis is None
                    and values["observed"].get("tilt", 90) < 1e-4
                ):
                    issues.append(
                        f"{key} 当前完全竖直且无设计方位，请指定长轴或在造型中给出倾斜方向"
                    )
            if y.min() <= floor + tol:
                issues.append(f"{key} 触底或穿底，需要上移")
            if (
                y.min() >= lip - tol
                or y.max() <= lip + tol
                or not np.any((y.min(axis=1) <= lip) & (y.max(axis=1) >= lip))
            ):
                issues.append(f"{key} 必须从口沿伸入并部分露出")
                continue
            margin, low, high = shell.limits(body, 0)
            values["minLocalMargin"] = float(margin.min())
            if margin.min() <= shell.radial_tolerance:
                issues.append(f"{key} 穿壁或口沿间隙不足，最小局部余量 {margin.min():.5g}")
            # 偏心容器的反剪切和俯视投影都可能丢失高度差。必要时在三维空间找分离平面。
            solids[key] = body.reshape(-1, 3) @ shell.world
            horizontal = solids[key][:, [0, 2]]
            box = horizontal.min(axis=0), horizontal.max(axis=0)
            physical_tol = tol * np.linalg.norm(shell.world)
            for name, envelope in occupied.items():
                if not _separate((low, high), envelope, tol) and not _separate(
                    box, boxes[name], physical_tol
                ):
                    gap = _spatial_gap(solids[key], solids[name])
                    if gap > physical_tol:
                        values.setdefault("planeGaps", {})[name] = gap
                        continue
                    values["unresolvedPair"] = name
                    issues.append(f"{key} 与 {name} 的插入段无法证明分离，请错开")
                    break
            occupied[key] = (low, high)
            boxes[key] = box
        for key, part in self.outside.items():
            if not shell.external(part):
                issues.append(f"{key} 口外附件越过开口或无法排除穿壁，请提高或外移")
        return issues

    def solve(self, shell: Cavity, blockers: list[_Bounds]) -> tuple[Move, _Bounds] | None:
        """显式倾角不符时先转整组，再以转后的实际高度和截面求解。"""
        correction = None
        if self.pose and self.pose.tilt and len(self.parts) == 1:
            correction = tilt_correction(
                shell, next(iter(self.parts.values())), self.pose.tilt, self.design_axis
            )
        trial = self
        if correction is not None:
            turn, pivot = correction

            def rotated(items: dict[str, Coordinates]) -> dict[str, Coordinates]:
                return {
                    k: ((p @ shell.world - pivot) @ turn.T + pivot) @ shell.inverse
                    for k, p in items.items()
                }

            trial = _Insert(rotated(self.parts), rotated(self.outside), self.pose, self.design_axis)
        shifted = trial.shift(shell, blockers)
        if shifted is None:
            return None
        delta, envelope = shifted
        if correction is not None:
            return Move(delta, turn, pivot + shell.center), envelope
        return Move(delta), envelope

    def shift(self, shell: Cavity, blockers: list[_Bounds]) -> tuple[Coordinates, _Bounds] | None:
        """保留已有深度优先，必要时搜索允许的中间深度。整组共享一个水平位移。"""
        floor, lip = shell.heights[[0, -1]]
        pad = 4 * shell.tolerance
        lower = max(
            max(floor - part[:, :, 1].min(), lip - part[:, :, 1].max())
            for part in self.parts.values()
        )
        upper = min(lip - part[:, :, 1].min() for part in self.parts.values())
        for part in self.outside.values():
            if not shell.external(part):
                lower = max(lower, lip - part[:, :, 1].min())
        lower, upper = lower + pad, upper - pad
        if self.pose is not None:
            height = full_height(shell)
            for part in self.parts.values():
                original = lip - part[:, :, 1].min()
                lower = max(lower, original - self.pose.depth[1] * height)
                upper = min(upper, original - self.pose.depth[0] * height)
        if lower > upper:
            return None
        # 浮空时避免只压下一个精度单位造成假插入。几何无解则留给设计者改形。
        middle = (lower + upper) / 2
        heights = (
            [max(lower, 0.0), middle, lower, (middle + upper) / 2]
            if upper > 0
            else [middle, lower, (middle + upper) / 2]
        )
        if self.pose is not None:
            heights = [
                np.clip(0.0, lower, upper),
                middle,
                lower,
                upper,
                (lower + middle) / 2,
                (upper + middle) / 2,
            ]
        for rise in dict.fromkeys(heights):
            limits = [shell.limits(part, rise) for part in self.parts.values()]
            bounds = np.minimum.reduce([entry[0] for entry in limits]) - 4 * shell.radial_tolerance
            if not np.isfinite(bounds).all():
                continue
            directions = shell.directions
            low = np.minimum.reduce([entry[1] for entry in limits])
            high = np.maximum.reduce([entry[2] for entry in limits])
            if self.pose and self.pose.offset is not None:
                # 给定轴向深度后入口约束唯一确定水平位移，不能再把它投影到其他空位。
                part = next(iter(self.parts.values()))
                at = entry_center(part, lip - rise)
                if at is None:
                    continue
                delta = np.asarray(self.pose.offset) * shell.radius[-1] - at
                projected = directions @ delta
                if np.any(projected > bounds) or any(
                    not _separate((low + projected, high + projected), other, pad / 2)
                    for other in blockers
                ):
                    continue
            else:
                delta = _avoid(directions, bounds, (low, high), blockers, pad)
            if delta is not None:
                move = np.array([delta[0], rise, delta[1]]) @ shell.world
                shift = directions @ delta
                return move, (low + shift, high + shift)
        return None


def _locked(
    spec: Record, plan: Record, targets: Structure, members: set[str], ids: set[str]
) -> bool:
    # 不得拉开跨组的多端关系、支撑、连续表面或已有动作。
    links = [
        {j["parent"], j["child"]} | ({j["via"]} if j.get("via") else set())
        for j in plan.get("joints", [])
    ]
    links.extend({s.load, *s.bases} for s in targets.supports)
    links.extend({b.root, *b.arms} for b in targets.branches)
    links.extend(set(chain["parts"]) for chain in plan.get("chains", []))
    seams = [{s["left"], s["right"]} for s in spec.get("seams", [])]
    seams.extend({p["id"] for p in f["ports"]} for f in spec.get("forks", []))
    return bool(
        spec.get("motions")
        or any(edge & members and edge - members for edge in links)
        or any(edge & ids and edge - ids for edge in seams)
    )


def _arrange(
    shell: Cavity,
    occupied: dict[str, _Bounds],
    pending: list[tuple[_Insert, list[str]]],
    movable: list[tuple[_Insert, list[str]]],
) -> _Moves:
    """优先安放指定入口，原有自由件只在占用了指定入口时让位，最后处理其余故障件。"""
    fixed = [(u, ids) for u, ids in pending if u.pose and u.pose.offset is not None]
    other = [(u, ids) for u, ids in pending if not u.pose or u.pose.offset is None]
    held = movable if fixed else []
    changing = {name for _, ids in pending + held for name in ids}
    blockers = [bounds for name, bounds in occupied.items() if name not in changing]
    moves: _Moves = {}
    for active, queue in ((True, fixed), (False, held), (True, other)):
        for unit, ids in queue:
            if not active:
                existing = [occupied[name] for name in unit.parts]
                if all(
                    _separate(here, there, shell.tolerance)
                    for here in existing
                    for there in blockers
                ):
                    blockers.extend(existing)
                    continue
            shifted = unit.solve(shell, blockers)
            if shifted is not None:
                movement, envelope = shifted
                blockers.append(envelope)
                moves.update({name: movement for name in ids})
    return moves


def _inspect(spec: Record, plan: Record, targets: Structure, moves: _Moves | None) -> Record:
    report: Record = {"issues": [], "vessels": []}
    vessels = {f.id for f in targets.forms if f.cavity == "open"}
    members = plan.get("members", [])
    requested = {m["id"]: m["parent"] for m in members if m.get("joint") == "insert"}
    if any(m.get("insertPose") is not None for m in members):
        defects = insert_evidence(plan, targets)["issues"]
        report["issues"].extend(f"{e['id']} · {e['reason']}" for e in defects)
    for key, parent in requested.items():
        if parent not in vessels:
            report["issues"].append(f"{key} 的父件 {parent} 缺少 open 空腔")
    if not vessels:
        return report
    scene, geometry = prepare_rest(spec)
    index = {o.id: i for i, o in enumerate(scene.objects)}
    bindings = {r["id"]: r["instances"] for r in identity_report(plan, spec)["members"]}
    counts = {m["id"]: m.get("count") or 1 for m in members}
    intent = {m["id"]: m.get("insertPose") for m in members}
    long_axes = {f.id: f.axis for f in targets.forms if f.kind == "long"}
    meshes = {m.id: m for m in scene.meshes}
    for key in sorted(vessels):
        ids = bindings.get(key, [])
        row: Record = {"id": key, "inserts": []}
        report["vessels"].append(row)
        if len(ids) != 1:
            report["issues"].append(f"{key} 须保留一个独立容器实例")
            continue
        i = index[ids[0]]
        item = scene.objects[i]
        try:
            shell = inspect_cavity(item, meshes[item.mesh], geometry.triangles[geometry.owner == i])
        except ValueError as exc:
            report["issues"].append(f"{key} · {exc}")
            continue
        row.update(shell.stats)
        occupied: dict[str, _Bounds] = {}
        boxes: dict[str, _Bounds] = {}
        solids: dict[str, Coordinates] = {}
        pending: list[tuple[_Insert, list[str]]] = []
        movable: list[tuple[_Insert, list[str]]] = []
        for root, parent in requested.items():
            if parent != key:
                continue
            group = {root}
            # 装配图按父件在前排列，仅追随已显式依附的子件。
            for part in members:
                if part.get("parent") in group and part.get("joint") != "free":
                    group.add(part["id"])
            ids = [name for m in sorted(group) for name in bindings.get(m, [])]
            if (
                any(len(bindings.get(m, [])) != counts[m] for m in group)
                or len(set(ids)) != len(ids)
                or item.id in ids
                or group & vessels
            ):
                report["issues"].append(f"{root} 未保留独立的插入件、附件或规定的实例数量")
                continue
            local = {
                name: shell.local(geometry.triangles[geometry.owner == index[name]]) for name in ids
            }
            direct = {name: local.pop(name) for name in bindings[root]}
            try:
                pose = Insertion.model_validate(intent[root]) if intent[root] is not None else None
            except ValueError:
                report["issues"].append(f"{root} 插入姿态无效，请检查深度、入口偏移及倾角")
                continue
            if pose and pose.offset is not None and len(direct) != 1:
                report["issues"].append(f"{root} 明确入口偏移的插入件须为独立单件")
                continue
            unit = _Insert(direct, local, pose, long_axes.get(root))
            errors = unit.measure(shell, occupied, boxes, solids, row)
            report["issues"].extend(errors)
            if moves is None or _locked(spec, plan, targets, group, set(ids)):
                continue
            if errors:
                pending.append((unit, ids))
            elif not pose or pose.offset is None:
                movable.append((unit, ids))
        if moves is not None and pending:
            moves.update(_arrange(shell, occupied, pending, movable))
    return report


def shell_report(spec: Record, plan: Record, targets: Structure) -> Record:
    """可单独调用的实际网格验收。报告局部半空间余量与世界单位深度，不用设计值冒充实测值。"""
    return _inspect(spec, plan, targets, None)


def fit_shells(
    task: CreativeSession | None, spec: Record, plan: Record, targets: Structure
) -> Record:
    """仅提交复核通过的整组刚体变换。阵列必须共享同一解，不展开、不改名。"""
    moves: _Moves = {}
    before = _inspect(spec, plan, targets, moves)
    if not moves:
        return spec
    candidate = deepcopy(spec)
    for item in candidate["objects"]:
        if item["id"] in moves:
            moves.pop(item["id"]).apply(item)
    for array in candidate.get("arrays", []):
        ids = [
            f"{array['id']}.{row}.{col}"
            for row in range(array.get("rows", 1))
            for col in range(array["count"])
        ]
        if ids[0] in moves and all(moves.get(key) is moves[ids[0]] for key in ids):
            moves[ids[0]].apply(array)
            for key in ids:
                moves.pop(key)
    if moves:
        return spec
    try:
        checked = shell_report(candidate, plan, targets)
    except ValueError:
        return spec
    if checked["issues"]:
        return spec
    if task is not None:
        task.save("shell-fit", {"before": before, "after": checked})
    return candidate
