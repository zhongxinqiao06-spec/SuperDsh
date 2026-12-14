"""将已签核的结构关系和设计者给出的空间偏好解成统一世界坐标，不写回审批数据。"""

from dataclasses import dataclass
from itertools import combinations, pairwise
from math import acos, degrees

import numpy as np

from toolkits.studio_chat.craft_articulation import chain_evidence
from toolkits.studio_chat.craft_rig_geometry import reach_path, separation
from toolkits.studio_chat.craft_targets import FormTarget, Structure
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import _Array


def _angle(a: _Array, b: _Array) -> float:
    return degrees(acos(max(-1.0, min(1.0, float(a @ b)))))


def _vector(raw: object, size: int = 3) -> _Array:
    if (
        not isinstance(raw, (list, tuple))
        or len(raw) != size
        or any(type(x) not in (float, int) or not -1e7 <= x <= 1e7 for x in raw)
    ):
        raise ValueError(f"锚点需要 {size} 个有限设计坐标")
    return np.asarray(raw, float)


def _radii(size: _Array, axis: _Array, length: float) -> _Array:
    # 与放样器的第一横截面轴一致。扣除轴线的投影后，估算横截面直径。
    side = np.array([-axis[1], axis[0], 0.0])
    if np.linalg.norm(side) < 1e-8:
        side = np.array([1.0, 0.0, 0.0])
    side /= np.linalg.norm(side)
    widths = []
    remain = size - abs(axis) * length
    for lateral in (side, np.cross(axis, side)):
        i = int(np.argmax(abs(lateral)))
        width = max(min(size), remain[i] / abs(lateral[i]))
        widths.append(min(size[i] / abs(lateral[i]), width))
    return np.asarray(widths) / 2


@dataclass
class _Bone:
    points: _Array
    radius: _Array
    axis: _Array
    size: _Array
    requested: _Array
    pins: dict[int, _Array]

    @property
    def center(self) -> _Array:
        return (self.points[0] + self.points[1]) * 0.5

    @property
    def direction(self) -> _Array:
        line = self.points[1] - self.points[0]
        return line / np.linalg.norm(line)

    def record(self) -> Record:
        return dict(
            start=self.points[0].tolist(),
            end=self.points[1].tolist(),
            center=self.center.tolist(),
            radius=self.radius.tolist(),
            axisDeviation=_angle(self.axis, self.direction),
            centerShift=float(np.linalg.norm(self.center - self.requested)),
        )


def _bone(form: FormTarget, raw: Record, length: float | None) -> _Bone:
    if not isinstance(raw, dict) or raw.keys() - {"center", "radius", "start", "end", "length"}:
        raise ValueError(f"{form.id} 的空间锚点含未知字段")
    center = _vector(raw.get("center"))
    size = np.asarray(form.size, float)
    axis = np.asarray(form.axis, float)
    axis /= np.linalg.norm(axis)
    span = float(min(s / abs(a) for a, s in zip(axis, size, strict=True) if abs(a) > 1e-8))
    # 调用方按明确横截面投影长杆后，包络包含了杆径。复用已求出的轴长，不能按包络再次伸长。
    if "length" in raw:
        actual = _vector([raw["length"]], 1)[0]
        if length is not None or form.kind != "long" or not 1e-8 < actual <= span * (1 + 1e-8):
            raise ValueError(f"{form.id} 长度提示必须来自可容纳该轴长的非链长杆")
        span = float(actual)
    pins = {i: _vector(raw[k]) for i, k in enumerate(("start", "end")) if k in raw}
    line = axis * (length or span)
    points = np.array([center - line * 0.5, center + line * 0.5])
    if length is None:
        if len(pins) == 2:
            points = np.stack([pins[0], pins[1]])
            span = float(np.linalg.norm(points[1] - points[0]))
            if "length" in raw and not np.isclose(span, raw["length"], rtol=1e-8, atol=1e-8):
                raise ValueError(f"{form.id} 长度提示与指定端点冲突")
            if span < 1e-8:
                raise ValueError(f"{form.id} 非链件的起点与终点不能重合")
        elif pins:
            k = next(iter(pins))
            points += pins[k] - points[k]
    radii = _vector(raw["radius"], 2) if "radius" in raw else _radii(size, axis, length or span)
    if min(radii) <= 0:
        raise ValueError(f"{form.id} 的截面半径必须为正")
    return _Bone(points, radii, axis, size, center, pins)


def _chain(row: Record, bones: dict[str, _Bone], issues: list[str], seen: set[str]) -> None:
    names = row["parts"]
    axes = np.asarray(row["axes"])
    lengths = np.asarray(row["lengths"])
    centers = np.stack([bones[k].requested for k in names])
    locked: dict[int, _Array] = {}
    for i, k in enumerate(names):
        b = bones[k]
        for j, p in (dict(enumerate(b.points)) if k in seen else b.pins).items():
            if np.linalg.norm(locked.setdefault(i + j, p) - p) > 1e-7:
                issues.append(f"{k} 的共享关节存在互相矛盾的硬锚点")
    path = np.vstack((np.zeros(3), np.cumsum(axes * lengths[:, None], axis=0)))
    if locked:
        keys = sorted(locked)
        a, z = keys[0], keys[-1]
        path += locked[a] - path[a]
        if z != a:
            path[z:] += locked[z] - path[z]
        for start, end in pairwise(keys):
            points, error = reach_path(
                locked[start], locked[end], lengths[start:end], axes[start:end], centers[start:end]
            )
            path[start : end + 1] = points
            if error:
                issues.append(f"{names[start]}→{names[end - 1]} {error}")
                # 无解仍保持节长与连续性。其余硬锚点误差在统一复测中列出。
                path[end + 1 :] = points[-1] + np.cumsum(axes[end:] * lengths[end:, None], axis=0)
                break
    else:
        path += (centers - (path[1:] + path[:-1]) * 0.5).mean(axis=0)
    for i, key in enumerate(names):
        if key not in seen:
            bones[key].points = path[i : i + 2].copy()
            seen.add(key)


@dataclass
class _Link:
    a: str
    b: str
    delta: _Array
    label: str


def _closest(box: _Bone, point: _Array) -> _Array:
    offset = point - box.center
    half = box.size / 2
    contact = np.clip(offset, -half, half)
    if np.all(abs(offset) < half):
        side = int(np.argmin(half - abs(offset)))
        contact[side] = np.copysign(half[side], offset[side])
    return box.center + contact


def _links(plan: Record, targets: Structure, bones: dict[str, _Bone]) -> list[_Link]:
    links: list[_Link] = []
    starts = {c["parts"][0] for c in plan.get("chains", [])}
    ends = {c["parts"][-1] for c in plan.get("chains", [])}
    for c in plan.get("chains", []):
        for a, b in pairwise(c["parts"]):
            links.append(_Link(a, b, bones[a].points[1] - bones[b].points[0], "chain"))
    for fork in targets.branches:
        if fork.sharedRoot and fork.root in bones:
            for key in fork.arms:
                if key in bones:
                    ends.add(key)
                    links.append(
                        _Link(
                            fork.root,
                            key,
                            bones[fork.root].points[1] - bones[key].points[0],
                            "fork",
                        )
                    )
    for group in targets.supports:
        load = group.load
        for base in group.bases:
            if load in bones and base in ends and base in bones and len(group.bases) == 1:
                underside = bones[load].center - np.array([0.0, bones[load].size[1] / 2, 0.0])
                links.append(_Link(base, load, bones[base].points[1] - underside, "support"))
    placed = {frozenset((link.a, link.b)) for link in links}
    for m in plan["members"]:
        a, b = m.get("parent"), m["id"]
        if (
            a not in bones
            or b not in bones
            or m.get("joint") != "touch"
            or frozenset((a, b)) in placed
        ):
            continue
        if m.get("continuous"):
            links.append(_Link(a, b, bones[a].points[1] - bones[b].points[0], "continuous"))
        elif b in starts:
            point = bones[b].points[0]
            # 首端有指定位置且位于父件内时允许嵌入。初模只证必要的包络接触，最终检查真实三角面。
            if 0 in bones[b].pins and np.all(abs(point - bones[a].center) <= bones[a].size / 2):
                links.append(_Link(a, b, np.zeros(3), "base"))
            else:
                links.append(_Link(a, b, _closest(bones[a], point) - point, "base"))
        elif a in ends:
            point = bones[a].points[1]
            links.append(_Link(a, b, point - _closest(bones[b], point), "tip"))
    return links


def _position(
    bones: dict[str, _Bone], links: list[_Link]
) -> tuple[dict[str, str], set[str], dict[str, _Array]]:
    # 每条边约束两个刚体的相对平移。连通分量共用一次整体平移，硬锚点不参与平均。
    graph: dict[str, list[tuple[str, _Array]]] = {k: [] for k in bones}
    for link in links:
        graph[link.a].append((link.b, link.delta))
        graph[link.b].append((link.a, -link.delta))
    offsets: dict[str, _Array] = {}
    groups: dict[str, str] = {}
    fixed: set[str] = set()
    for root in sorted(bones, key=lambda k: not bones[k].pins):
        if root in groups:
            continue
        queue = [root]
        offsets[root] = np.zeros(3)
        groups[root] = root
        for k in queue:
            for other, delta in graph[k]:
                if other not in groups:
                    groups[other] = root
                    offsets[other] = offsets[k] + delta
                    queue.append(other)
        if bones[root].pins:
            fixed.add(root)
        else:
            mean = np.mean([offsets[k] for k in queue], axis=0)
            for k in queue:
                offsets[k] -= mean
    for k, b in bones.items():
        if b.pins:
            offsets[k] = np.zeros(3)
        b.points += offsets[k]
    return groups, fixed, offsets


def _separate(
    bones: dict[str, _Bone],
    links: list[_Link],
    chain: set[str],
    groups: dict[str, str],
    fixed: set[str],
) -> tuple[list[Record], int]:
    # 参考 PositionBasedDynamics.cpp 的距离约束。只平移整个未锁定连通分量，
    # 避免在消除包络重叠时破坏已签核的关节和承托关系。代理相交不等于实心网格相交。
    adjacent = {frozenset((link.a, link.b)) for link in links}
    pairs = [(a, b) for a, b in combinations(sorted(chain), 2) if frozenset((a, b)) not in adjacent]
    for turn in range(9):
        collisions = []
        changed = False
        for a, b in pairs:
            x, y = bones[a], bones[b]
            margin = float(min(x.radius) + min(y.radius))
            if np.any(x.points.min(axis=0) - y.points.max(axis=0) > margin) or np.any(
                y.points.min(axis=0) - x.points.max(axis=0) > margin
            ):
                continue
            gap, n = separation(x.points, y.points)
            if gap >= margin - 1e-8:
                continue
            collisions.append(
                dict(parts=[a, b], distance=gap, minimum=margin, overlap=margin - gap)
            )
            ra, rb = groups[a], groups[b]
            if turn == 8 or ra == rb or (ra in fixed and rb in fixed):
                continue
            move = (margin - gap) * n / (int(ra not in fixed) + int(rb not in fixed))
            for k, g in groups.items():
                if g == ra and ra not in fixed:
                    bones[k].points += move
                elif g == rb and rb not in fixed:
                    bones[k].points -= move
            changed = True
        if not changed:
            return collisions, turn
    raise AssertionError("已达碰撞迭代上限")


def _measure(raw: Record, design: Record, bones: dict[str, _Bone], issues: list[str]) -> Record:
    keys = design["parts"]
    segments = [bones[k] for k in keys]
    angles = [_angle(x.direction, y.direction) for x, y in pairwise(segments)]
    if (
        raw.get("angles")
        and max(abs(a - b) for a, b in zip(raw["angles"], angles, strict=True)) > 1e-5
    ):
        issues.append(f"{keys[0]} 两端位置与显式折角冲突，请重新给出锚点")
    lengths = [float(np.linalg.norm(b.points[1] - b.points[0])) for b in segments]
    error = max(abs(x - y) for x, y in zip(lengths, design["lengths"], strict=True))
    if error > 1e-6:
        issues.append(f"{keys[0]} 链长误差 {error:.5g}")
    return dict(
        parts=keys,
        lengths=lengths,
        totalLength=sum(lengths),
        reach=float(np.linalg.norm(segments[-1].points[1] - segments[0].points[0])),
        angles=angles,
        axisDeviation=[_angle(b.axis, b.direction) for b in segments],
        maxJointError=max(
            float(np.linalg.norm(a.points[1] - b.points[0])) for a, b in pairwise(segments)
        ),
        anchorError=max(
            (float(np.linalg.norm(p - b.points[i])) for b in segments for i, p in b.pins.items()),
            default=0.0,
        ),
    )


def _rod_surface(rod: _Bone, point: _Array) -> _Array:
    """在杆件有限圆柱代理上求最近点，空腔和真实渐变截面留给制网后实测。"""
    start, end = rod.points
    line = end - start
    u = float(np.clip(((point - start) @ line) / (line @ line), 0.0, 1.0))
    projected = start + u * line
    radial = point - projected
    radial -= rod.direction * (radial @ rod.direction)
    r = float(np.linalg.norm(radial))
    # 不延长杆端。圆柱内部保持原点，杆端以真实端面而非球冠求接触。
    return projected + radial * (min(1.0, float(min(rod.radius)) / r) if r > 0 else 0.0)


def _attachments(
    plan: Record, targets: Structure, bones: dict[str, _Bone], links: list[_Link]
) -> list[Record]:
    """仅将无其他约束的末级附件向有明确长轴的实心杆靠拢。杆及其它已联立节点不动。"""
    protected = {k for link in links for k in (link.a, link.b)}
    protected.update(
        k for j in plan.get("joints", []) for k in (j["parent"], j["child"], j.get("via")) if k
    )
    protected.update(k for b in targets.branches for k in (b.root, *b.arms))
    protected.update(k for s in targets.supports for k in (s.load, *s.bases))
    parents = {m.get("parent") for m in plan["members"]}
    members = {m["id"]: m for m in plan["members"]}
    forms = {f.id: f for f in targets.forms}
    result = []
    for child, b in bones.items():
        row = members[child]
        root = row.get("parent")
        if root not in bones or row.get("joint") != "touch" or row.get("continuous") or b.pins:
            continue
        if child in parents or root in protected or child in protected:
            continue
        if (
            forms[child].cavity != "none"
            or forms[root].cavity != "none"
            or forms[root].kind != "long"
        ):
            continue
        if members[root].get("profile") != "rod" and members[root].get("joint") != "insert":
            continue
        rod = bones[root]
        # 带方向的薄片或细杆优先接近端。对近等轴附件以世界椭球沿接触射线的支承点估算。
        if forms[child].kind == "long" and max(b.size) > 2 * min(b.size):
            surface = [_rod_surface(rod, p) for p in b.points]
            d = np.linalg.norm(np.asarray(surface) - b.points, axis=1)
            if abs(d[0] - d[1]) < 1e-8:
                continue
            near = int(np.argmin(d))
            endpoint = b.points[near]
            delta = surface[near] - endpoint
            if (endpoint - b.center) @ delta <= 0:
                continue
            port = "start" if near == 0 else "end"
        else:
            gap = _rod_surface(rod, b.center) - b.center
            scaled = float(np.linalg.norm(2 * gap / b.size))
            if scaled <= 1:
                continue
            delta = gap * (1 - 1 / scaled)
            port = "body"
        travel = float(np.linalg.norm(delta))
        if travel > float(np.linalg.norm(b.size)) or travel < 1e-8:
            continue
        b.points += delta
        result.append(
            dict(
                parts=[root, child],
                kind="attachment",
                port=port,
                shift=delta.tolist(),
                proxy=True,
                gap=0.0,
            )
        )
    return result


def solve_rig(plan: Record, targets: Structure, anchors: Record) -> Record:
    """按世界 X 右、Y 上、Z 向观者解算核心单件。center 为偏好，start/end 为硬锚点。

    仅显式的接点和承托参与联立。硬约束冲突返回 issues，不擅改节长。碰撞与朝向偏差
    独立返回，供粗模复核，不可据此跳过制网后的截面、承重和方向检查。
    """
    targets.bind(plan)
    singles = {
        m["id"] for m in plan["members"] if m["tier"] == "core" and (m.get("count") or 1) == 1
    }
    if not isinstance(anchors, dict) or set(anchors) != singles:
        raise ValueError(f"必须且仅能提供核心单件的空间锚点 {sorted(singles)}")
    evidence = chain_evidence(plan, targets)
    if evidence["issues"]:
        return dict(
            parts={},
            issues=[e["reason"] for e in evidence["issues"]],
            chains=[],
            contacts=[],
            collisions=[],
            iterations=0,
        )
    lengths = {
        k: v
        for row in evidence["chains"]
        for k, v in zip(row["parts"], row["lengths"], strict=True)
    }
    bones = {
        f.id: _bone(f, anchors[f.id], lengths.get(f.id)) for f in targets.forms if f.id in singles
    }
    issues: list[str] = []
    seen: set[str] = set()
    for row in evidence["chains"]:
        _chain(row, bones, issues, seen)
    links = _links(plan, targets, bones)
    groups, fixed, offsets = _position(bones, links)
    collisions, iterations = _separate(bones, links, seen, groups, fixed)
    contacts = []
    for link in links:
        gap = float(np.linalg.norm(offsets[link.b] - offsets[link.a] - link.delta))
        contacts.append(dict(parts=[link.a, link.b], kind=link.label, gap=gap))
        if gap > 1e-6:
            issues.append(f"{link.a}→{link.b} 的 {link.label} 装配无法兼容，偏差 {gap:.5g}")
    for k, b in bones.items():
        if any(np.linalg.norm(p - b.points[i]) > 1e-6 for i, p in b.pins.items()):
            issues.append(f"{k} 的硬锚点未能满足")
    contacts.extend(_attachments(plan, targets, bones, links))
    chains = [
        _measure(c, r, bones, issues)
        for c, r in zip(plan.get("chains", []), evidence["chains"], strict=True)
    ]
    return dict(
        parts={k: b.record() for k, b in bones.items()},
        issues=issues,
        chains=chains,
        contacts=contacts,
        collisions=collisions,
        iterations=iterations,
    )
