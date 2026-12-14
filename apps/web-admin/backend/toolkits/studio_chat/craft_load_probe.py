"""静态主体的分叉与支撑取证。以真实端部和接触带判断几何可行性，不推断材料密度或强度。"""

from itertools import combinations
from math import acos, degrees

import numpy as np

from toolkits.studio_chat.craft_identity import _families
from toolkits.studio_chat.craft_joint_probe import Probe
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import _Array, _closest, _distance_vector, _Shell, _shell


def _instances(
    names: list[str], groups: dict[str, list[str]], families: dict[str, list[str]], probe: Probe
) -> list[str]:
    keys: list[str] = []
    for name in names:
        values = groups.get(name)
        if not values:
            raise ValueError(f"{name} 未绑定到可核对的零件")
        for value in values:
            # 冻结的完整实例列表不能再次展开其中的首件。仅根 ID 以编译器记录展开。
            members = (
                families.get(value, [value])
                if len(values) == 1 or value not in probe.items
                else [value]
            )
            for key in members:
                if key not in probe.items:
                    raise ValueError(f"{name} 的实例 {key} 缺失")
                if key in keys:
                    raise ValueError(f"{name} 重复使用实例 {key}")
                keys.append(key)
    if not keys:
        raise ValueError("缺少可核验的部件")
    return keys


def _tol(a: _Shell, b: _Shell) -> float:
    return max(1e-6, 0.005 * min(a.size, b.size))


def _ends(probe: Probe, key: str) -> _Array:
    """优先用编译器的端盖，其他曲面仅在主轴清晰时用轴向两侧的极值带估计。"""
    try:
        ends = [probe.shell(key, side) for side in ("start", "end")]
        return np.stack([(s.low + s.high) * 0.5 for s in ends])
    except ValueError:
        p = np.unique(probe.faces[key].reshape(-1, 3), axis=0)
        _, singular, frame = np.linalg.svd(p - p.mean(axis=0), full_matrices=False)
        if len(singular) < 2 or singular[0] < 1.3 * singular[1]:
            raise ValueError(f"{key} 缺少明确的枝条长轴") from None
        t = p @ frame[0]
        span = np.ptp(t)
        return np.stack(
            [p[t <= t.min() + 0.06 * span].mean(axis=0), p[t >= t.max() - 0.06 * span].mean(axis=0)]
        )


def _clip(vertices: _Array, values: _Array) -> _Array:
    """按顶点的有符号距离裁切凸多边形。插值保留真实交线，不将外接矩形视作接触区。"""
    keep = values >= 0
    if keep.all() or not keep.any():
        return vertices[keep]
    out = []
    for i, point in enumerate(vertices):
        if keep[i - 1] != keep[i]:
            t = values[i - 1] / (values[i - 1] - values[i])
            out.append(vertices[i - 1] + t * (point - vertices[i - 1]))
        if keep[i]:
            out.append(point)
    return np.asarray(out)


def _zone(faces: _Array, start: _Array, end: _Array) -> _Shell:
    # 粗网格的侧面三角形可能贯穿整根杆，按纵向真实裁切才能排除仅中段交叉的假分叉。
    axis = end - start
    distance = 0.25 * float(axis @ axis) - (faces - start) @ axis
    parts = [faces[distance.min(axis=1) >= 0]]
    partial = (distance.min(axis=1) < 0) & (distance.max(axis=1) > 0)
    for triangle, values in zip(faces[partial], distance[partial], strict=True):
        poly = _clip(triangle, values)
        parts.append(poly[[[0, i, i + 1] for i in range(1, len(poly) - 1)]])
    clipped = np.concatenate(parts)
    if not len(clipped):
        raise ValueError("端部未形成可测三角面")
    return _shell(clipped)


def _arm(probe: Probe, key: str, roots: list[str]) -> Record:
    start, end = _ends(probe, key)
    length = float(np.linalg.norm(end - start))
    body = probe.shell(key)
    if length < 0.35 * body.size or length < 1e-7:
        raise ValueError("首尾过近，无法核实分叉方向")
    near, far = _zone(probe.faces[key], start, end), _zone(probe.faces[key], end, start)
    contacts = []
    for root in roots:
        anchor = probe.shell(root)
        for i, part in enumerate((near, far)):
            gap = float(np.linalg.norm(_closest(part, anchor, 4096)))
            contacts.append((gap / _tol(body, anchor), gap, i, root))
    ratio, gap, side, root = min(contacts)
    if side:
        start, end = end, start
    result: Record = dict(
        id=key,
        root=root,
        gap=gap,
        near=start.tolist(),
        tip=end.tolist(),
        direction=((end - start) / length).tolist(),
        length=length,
    )
    if ratio > 1:
        result["reason"] = "根端未与根件贴合"
    elif any(r <= 1 and i != side for r, _, i, _ in contacts):
        result["reason"] = "首尾均被根件截住，缺少独立的展开端"
    return result


def _branches(probe: Probe, roots: list[str], arms: list[str], count: int, row: Record) -> None:
    issues: list[str] = row["issues"]
    if count < 2 or len(arms) != count:
        issues.append(f"要求 {count} 枝且至少两枝，实际有 {len(arms)} 个独立实例")
    measured: list[Record] = []
    for key in arms:
        try:
            arm = _arm(probe, key, roots)
        except ValueError as error:
            issues.append(f"{key} {error}")
            continue
        measured.append(arm)
        if "reason" in arm:
            issues.append(f"{key} {arm['reason']}（{arm['root']}）")
    minimum = 180.0
    nearest: float | None = None
    conflicts: set[str] = set()
    for a, b in combinations(measured, 2):
        dot = float(np.dot(a["direction"], b["direction"]))
        angle = degrees(acos(max(-1.0, min(1.0, dot))))
        minimum = min(minimum, angle)
        separation = float(
            np.linalg.norm(np.subtract(a["tip"], b["tip"])) / min(a["length"], b["length"])
        )
        nearest = separation if nearest is None else min(nearest, separation)
        # 一组完全重叠的实例只需逐件报告一次，但最小夹角和端距仍测全表。
        if (angle < min(8.0, 120 / max(len(arms), 2)) or separation < 0.04) and b[
            "id"
        ] not in conflicts:
            conflicts.add(b["id"])
            issues.append(f"{a['id']} 与 {b['id']} 展开方向或枝端重合")
    row.update(
        arms=measured,
        count=len(arms),
        expected=count,
        minAngle=minimum if len(measured) > 1 else None,
        minRelativeTipDistance=nearest,
    )


def _enclosed(point: _Array, faces: _Array) -> bool:
    """用实际三角形对一点张开的有向立体角识别根内接点。空腔或包围盒内的空白处不能冒充根实体。"""
    a, b, c = (faces - point).transpose(1, 0, 2)
    x, y, z = (np.linalg.norm(v, axis=1) for v in (a, b, c))
    det = np.einsum("ij,ij->i", a, np.cross(b, c))
    base = x * y * z + (a * b).sum(axis=1) * z + (b * c).sum(axis=1) * x + (c * a).sum(axis=1) * y
    winding = np.arctan2(det, base).sum() / (2 * np.pi)
    return abs(abs(float(winding)) - 1.0) < 1e-6


def _junction(probe: Probe, root: str, arms: list[Record]) -> Record:
    """要求所有近端与母件共有一个可复测的三维位置，防止 A 靠 B、B 靠 C 被误当成三枝同根。"""
    base = probe.shell(root)
    caps = []
    checks = []
    for arm in sorted(arms, key=lambda item: item["id"]):
        key = arm["id"]
        # _arm 会翻转枝条方向。按其已核定的近端反查真实端盖、开口环或极点，拒绝仅有长轴投影的构件。
        ends = [(side, probe.shell(key, side)) for side in ("start", "end")]
        near = np.asarray(arm["near"])
        side, cap = min(
            ends, key=lambda pair: np.linalg.norm((pair[1].low + pair[1].high) / 2 - near)
        )
        caps.append(cap)
        # 同一套接触公差。端面非退化时再按局部尺度收紧，避免细长件只因轴长而跨过明显的间隙。
        tolerance = _tol(probe.shell(key), base)
        if cap.size > 0:
            tolerance = min(tolerance, _tol(cap, base))
        checks.append(dict(id=key, end=side, tolerance=tolerance))
    tol = np.asarray([r["tolerance"] for r in checks])
    low = np.max([cap.low for cap in caps] - tol[:, None], axis=0)
    high = np.min([cap.high for cap in caps] + tol[:, None], axis=0)
    witness: Record = {"verified": False, "root": root, "checks": checks}
    fork = probe.forks.get(root)
    if fork and set(fork) == {root, *(check["id"] for check in checks)}:
        # 真融合已无平端盖。四通的各条接合线不必在表面同一点交汇，改查每条枝根
        # 都与母件共边，且拟定的共根中心确实在整张封闭网格内。各枝的独立展开仍由 _arm 验证。
        common = np.mean([probe.fork_center(k, side) for k, side in fork.items()], axis=0)
        rim = probe.shell(root, fork[root]).faces[:, :2]
        edges = {tuple(edge.ravel()) for edge in rim}
        for check, cap in zip(checks, caps, strict=True):
            check["sharedEdges"] = sum(tuple(edge[1::-1].ravel()) in edges for edge in cap.faces)
        witness.update(point=common.tolist(), fused=True)
        witness["verified"] = all(
            check["end"] == fork[check["id"]] and check["sharedEdges"] for check in checks
        ) and _enclosed(common, np.vstack([probe.faces[k] for k in fork]))
        return witness
    if (low > high).any():
        # 外接盒只做快速否决，正向证明必须复查三角面。
        witness["separationLowerBound"] = float(np.linalg.norm(np.maximum(low - high, 0)))
        return witness
    point = np.clip(np.mean([a["near"] for a in arms], axis=0), low, high)
    best: Record | None = None
    # 最多八轮局部投影。每一轮在同一点复算全部端面的真实间距，未收敛不作为通过依据。
    for _ in range(8):
        offsets = np.stack(
            [_distance_vector(np.broadcast_to(point, cap.faces.shape), cap.faces) for cap in caps]
        )
        gaps = np.linalg.norm(offsets, axis=1)
        for check, gap in zip(checks, gaps, strict=True):
            check["gap"] = float(gap)
        witness["point"] = point.tolist()
        if np.all(gaps <= tol):
            # 分支起点允许位于根实体内部。相交及独立展开端已经由 _arm 分别验证。
            offset = _closest(_shell(np.broadcast_to(point, (1, 3, 3))), base, 4096)
            distance = float(np.linalg.norm(offset))
            witness["rootSurfaceGap"] = distance
            if distance <= tol.min() or _enclosed(point, probe.faces[root]):
                witness["verified"] = True
                return witness
            # 未能触及母件时保留最接近的同端点证据。后续轮次的端距不能和本次根件距离混用。
            if best is None or distance < best["rootSurfaceGap"]:
                best = {**witness, "checks": [c.copy() for c in checks]}
        else:
            offset = offsets[int(np.argmax(gaps / tol))]
        next_point = np.clip(point + offset, low, high)
        if np.array_equal(next_point, point):
            break
        point = next_point
    return best or witness


def _shared_root(probe: Probe, roots: list[str], row: Record) -> None:
    """仅显式要求同一分叉点时执行，不改变旧版共用支架与对称安装的判定。"""
    row["sharedRoot"] = True
    arms = row["arms"]
    if (
        len(roots) != 1
        or len(arms) < 2
        or len(arms) != row["expected"]
        or any("reason" in a for a in arms)
    ):
        row["issues"].append("同根分叉须有唯一根实例和完整、已贴合的分枝端面")
        return
    witness = _junction(probe, roots[0], arms)
    row["junction"] = witness
    if not witness["verified"]:
        row["issues"].append("分枝近端未在同一根件局部汇合，不能以不同挂接位置充当同根分叉")


def _opposed(row: Record, axis: str) -> None:
    """分开不等于分处两侧。对有向双枝，同时检查根部身份、近远端走向与梢端位置。"""
    arms = row["arms"]
    if axis not in {"x", "y", "z"} or len(arms) != 2 or arms[0]["root"] != arms[1]["root"]:
        row["issues"].append("双侧展开缺少唯一共根或两根可测分枝")
        return
    i = "xyz".index(axis)
    mid = (arms[0]["near"][i] + arms[1]["near"][i]) / 2
    row["opposedAxis"] = axis
    for sign, arm in zip((-1, 1), arms, strict=True):
        if (
            sign * arm["direction"][i] <= 1e-5
            or sign * (arm["tip"][i] - mid) <= 1e-5 * arm["length"]
        ):
            row["issues"].append(
                f"{arm['id']} 未向约定的 {axis.upper()} 轴{'负' if sign < 0 else '正'}侧展开"
            )


def _center(faces: _Array) -> _Array:
    # 用表面积加权，避免高细分网格把形心拉向局部密集的顶点簇。
    area = np.linalg.norm(np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0]), axis=1)
    if area.sum() <= 1e-12:
        raise ValueError("退化表面无法确定形心")
    return np.average(faces.mean(axis=1), weights=area, axis=0)


def _hull(points: _Array) -> _Array:
    """单调链求 XZ 接触点的凸包，保留多个支点之间的承接范围。"""
    rows = np.unique(points, axis=0).tolist()

    def half(order: list[list[float]]) -> list[list[float]]:
        path: list[list[float]] = []
        for p in order:
            while len(path) > 1:
                a, b = path[-2:]
                if (b[0] - a[0]) * (p[1] - a[1]) > (b[1] - a[1]) * (p[0] - a[0]):
                    break
                path.pop()
            path.append(p)
        return path[:-1]

    return np.asarray(half(rows) + half(rows[::-1]), dtype=float).reshape(-1, 2)


def _facets(faces: _Array, level: float, sign: int) -> tuple[_Array, _Array]:
    """筛出可能上下相承的非竖直三角面，得到世界高度 y = ax + bz + c。"""
    normal = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
    mask = (np.abs(normal[:, 1]) > 0.15 * np.linalg.norm(normal, axis=1)) & (
        ((faces[:, :, 1] - level) * sign).max(axis=1) >= 0
    )
    normal, faces = normal[mask], faces[mask]
    plane = -normal[:, [0, 2]] / normal[:, 1:2]
    intercept = faces[:, 0, 1] - (plane * faces[:, 0][:, [0, 2]]).sum(axis=1)
    return faces, np.column_stack((plane, intercept))


def _patch(
    top: _Array, bottom: _Array, plane: _Array, other: _Array, tol: float, embed: float
) -> _Array:
    """对一对三角面依次裁切投影重叠区和真实高度接触带。"""
    poly = top[:, [0, 2]]
    footprint = bottom[:, [0, 2]]
    for index, p in enumerate(footprint):
        edge = footprint[index - 1] - p
        n = np.array([-edge[1], edge[0]])
        if (footprint[index - 2] - p) @ n < 0:
            n = -n
        poly = _clip(poly, (poly - p) @ n)
        if len(poly) < 3:
            return np.empty((0, 2))
    diff = plane - other
    poly = _clip(poly, tol - diff[2] - poly @ diff[:2])
    return _clip(poly, embed + diff[2] + poly @ diff[:2])


def _footprint(probe: Probe, key: str, base: str, center: _Array) -> _Array:
    a, b = probe.shell(key), probe.shell(base)
    tol = _tol(a, b)
    other = _center(probe.faces[base])
    if center[1] <= other[1] + 1e-6:
        raise ValueError("支承没有位于受载件下方")
    if np.linalg.norm(_closest(a, b, 4096)) > tol:
        raise ValueError("实际表面未贴合")
    embed = max(tol, 0.05 * min(a.high[1] - a.low[1], b.high[1] - b.low[1]))
    upper, planes = _facets(probe.faces[key], center[1], -1)
    lower, others = _facets(probe.faces[base], other[1], 1)
    low, high = lower.min(axis=1), lower.max(axis=1)
    strips = []
    checked = 0
    # 分批筛选防止两张高细分曲面产生完整笛卡尔积。超过预算不可按局部检查推断整件通过。
    for i in range(0, len(upper), 32):
        block = upper[i : i + 32]
        keep = (
            (block.min(axis=1)[:, None] <= high + [0, tol, 0])
            & (block.max(axis=1)[:, None] >= low - [0, embed, 0])
        ).all(axis=-1)
        checked += int(keep.sum())
        if checked > 4096:
            raise ValueError("潜在接触面超过核验预算")
        for j, k in zip(*np.nonzero(keep), strict=True):
            band = _patch(block[j], lower[k], planes[i + j], others[k], tol, embed)
            if len(band) >= 3:
                # 多个零面积点、线段接触不能拼出一个虚假的承托面。
                local = band - band[0]
                twice = local[:-1, 0] @ local[1:, 1] - local[:-1, 1] @ local[1:, 0]
                if abs(twice) > 1e-12 * min(a.size, b.size) ** 2:
                    strips.append(band)
    hull = _hull(np.concatenate(strips)) if strips else np.empty((0, 2))
    if len(hull) < 3:
        raise ValueError("仅侧向接触、穿插过深或承接面积不足")
    return hull


def _supports(probe: Probe, loads: list[str], bases: list[str], row: Record) -> None:
    issues: list[str] = row["issues"]
    touched: set[str] = set()
    rows: list[Record] = []
    for key in loads:
        center = _center(probe.faces[key])
        contacts: list[Record] = []
        patches: list[_Array] = []
        for base in bases:
            try:
                hull = _footprint(probe, key, base, center)
            except ValueError as error:
                contacts.append(dict(base=base, reason=str(error)))
                continue
            touched.add(base)
            anchor = (hull.max(axis=0) + hull.min(axis=0)) / 2
            span = np.ptp(hull, axis=0)
            for prior in contacts:
                if (
                    "center" in prior
                    and np.allclose(prior["span"], span, rtol=0.01)
                    and np.linalg.norm(np.subtract(prior["center"], anchor))
                    < 0.01 * np.linalg.norm(span)
                ):
                    issues.append(f"{key} 的支承 {base} 与 {prior['base']} 接触区重合")
            patches.append(hull)
            contacts.append(
                dict(base=base, center=anchor.tolist(), span=span.tolist(), vertices=len(hull))
            )
        item: Record = dict(id=key, areaCenter=center.tolist(), contacts=contacts)
        rows.append(item)
        if not patches:
            issues.append(f"{key} 未发现来自下方的有效承接面")
            continue
        boundary = _hull(np.concatenate(patches))
        edges = np.roll(boundary, -1, axis=0) - boundary
        offset = center[[0, 2]] - boundary
        margin = float(
            (
                (edges[:, 0] * offset[:, 1] - edges[:, 1] * offset[:, 0])
                / np.linalg.norm(edges, axis=1)
            ).min()
        )
        item.update(margin=margin, boundary=boundary.tolist())
        if margin < -max(1e-6, 0.005 * np.linalg.norm(np.ptp(boundary, axis=0))):
            issues.append(f"{key} 形心投影偏出支撑范围")
    for base in bases:
        if base not in touched:
            reason = next(c["reason"] for c in rows[0]["contacts"] if c["base"] == base)
            issues.append(f"{base} 无有效支承，{reason}")
    row.update(loads=rows, bases=bases)


def probe_load(
    spec: Record, groups: dict[str, list[str]], branches: list[Record], supports: list[Record]
) -> Record:
    """按设计映射展开真实实例，核实分叉和竖向支撑。仅返回可序列化诊断，不修改工程。"""
    result: Record = dict(issues=[], branches=[], supports=[])
    if not branches and not supports:
        return result
    probe = Probe(spec)
    _, families = _families(spec)
    for mode, requests, owner, parts in (
        ("branches", branches, "root", "arms"),
        ("supports", supports, "load", "bases"),
    ):
        for request in requests:
            name = request.get(owner, "?")
            row: Record = {owner: name, "issues": []}
            result[mode].append(row)
            try:
                primary = _instances([name], groups, families, probe)
                related = _instances(request.get(parts, []), groups, families, probe)
                if shared := set(primary) & set(related):
                    raise ValueError("不能自连接 " + ", ".join(sorted(shared)))
                if len(primary) * len(related) > 128 or len(related) > 64:
                    raise ValueError("展开后的实例关系超过测量预算")
                if mode == "branches":
                    _branches(probe, primary, related, request.get("count", 0), row)
                    if not isinstance(request.get("sharedRoot", False), bool):
                        raise ValueError("sharedRoot 须为布尔值")
                    if request.get("sharedRoot"):
                        _shared_root(probe, primary, row)
                    if request.get("opposedAxis"):
                        if len(primary) != 1 or any(len(groups[k]) != 1 for k in request["arms"]):
                            raise ValueError("双侧分枝根或两侧实例无法唯一定位")
                        _opposed(row, request["opposedAxis"])
                else:
                    _supports(probe, primary, related, row)
            except ValueError as exc:
                row["issues"].append(str(exc))
            result["issues"].extend(f"{name} · {reason}" for reason in row["issues"])
    return result
