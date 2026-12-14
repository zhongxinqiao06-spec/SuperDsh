"""把冻结的截面宽度编译为局部放样或旋转控制环，复用既有网格与面数上限。"""

import numpy as np

from toolkits.studio_chat.craft_section_probe import probe_shape
from toolkits.studio_chat.craft_shell_mesh import profile_radii
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Instance, _build, _Lathe, _Loft, _rotation
from toolkits.studio_chat.scene_sweep import _frame, _interpolate


def _world(mesh: _Loft | _Lathe, obj: Instance) -> np.ndarray:
    """沿用制网器的单精度变换，同时拦截反折面。仅展开当前原型。"""
    vertices, normals = _build(mesh)
    cross = np.cross(vertices[:, 1] - vertices[:, 0], vertices[:, 2] - vertices[:, 0])
    if np.any(np.sum(cross * normals.mean(axis=1), axis=1) <= 0):
        raise ValueError("放样曲面存在反折，不能反求截面")
    return (
        (vertices * np.asarray(obj.scale, np.float32)) @ _rotation(obj.rotation).T
        + np.asarray(obj.position, np.float32)
    ).astype(float)


def _insert(
    mesh: _Loft, centers: np.ndarray, levels: np.ndarray, gaps: np.ndarray, projection: np.ndarray
) -> tuple[np.ndarray, np.ndarray, int] | None:
    """在未覆盖的需求处取原曲线上的中间环。减少每段细分，环向采样、边界和总面数上限保持不变。"""
    if mesh.roundStart or mesh.roundEnd or mesh.steps <= 2:
        return None
    points = np.asarray(mesh.sections)
    count = len(points) - 1
    capacity = min(3, 47 - count, count * mesh.steps // 2 - count)
    if capacity < 1:
        return None
    chosen: list[int] = []
    resolution = 32
    # 插入点由原样条投影的主轴坐标决定，不把样条参数等同于空间距离。
    curve = _interpolate(points, resolution)[0]
    depth = (curve[:, :3] - points[0, :3]) @ projection + centers[0]
    if not (np.all(np.diff(depth) > 0) or np.all(np.diff(depth) < 0)):
        return None
    # 已有结点优先原位修正。稀疏的双端体也需要保留中间的宽度峰值。
    for k in np.argsort(-np.abs(gaps), kind="stable"):
        if (count > 1 and abs(gaps[k]) <= 0.23) or len(chosen) >= capacity:
            break
        index = int(np.argmin(np.abs(depth - levels[k])))
        if 5 <= index % resolution <= resolution - 5 and all(abs(c - index) >= 5 for c in chosen):
            chosen.append(index)
    if not chosen:
        return None
    indices = sorted(chosen)
    at = np.asarray(indices) // resolution + 1
    return (
        np.insert(points, at, curve[indices], axis=0),
        np.insert(centers, at, depth[indices]),
        count * mesh.steps // (count + len(indices)),
    )


def _trial(
    points: np.ndarray, u: np.ndarray, levels: np.ndarray, gain: np.ndarray, steps: int
) -> Record | None:
    # 双半径使用同一局部倍率，保持偏心与端部接合面，避免把薄片变厚。
    factors = np.clip(np.interp(u, [0, *levels, 1], [1, *gain, 1]), 2 / 3, 1.5)
    if len(u) < 3 or np.allclose(factors[1:-1], 1):
        return None
    fixed = points.copy()
    fixed[1:-1, 3:] *= factors[1:-1, None]
    return {"sections": fixed.tolist(), "steps": steps}


def _aspect(faces: np.ndarray, size: list[float]) -> float:
    ratios = np.ptp(faces.reshape(-1, 3), axis=0) / size
    return float(max(ratios) / max(min(ratios), 1e-9))


def _guard_transition(original: np.ndarray, controls: np.ndarray, patch: Record) -> Record | None:
    """约束接合端的径向斜率，防止补环在很短的间距里挤出凹槽。冲突时退回原稿。"""
    rows = np.asarray(patch["sections"], float)
    distance = np.linalg.norm(np.diff(rows[:, :3], axis=0), axis=1)
    if np.any(distance < 1e-6):
        return None
    low = np.zeros_like(rows[:, 3:])
    high = np.full_like(low, np.inf)
    for sign in (1, -1):
        base = original[::sign]
        ref = controls[::sign, 3:]
        start = ref[0]
        arc = np.cumsum(distance[::sign])
        slope = (base[1, 3:] - start) / np.linalg.norm(base[1, :3] - base[0, :3])
        lo, hi = low[::sign], high[::sign]
        # 约束的是半径相对弦长的变化，放大、反向以及插入不等距控制环不会放宽限制。
        # 相对原端部每走一单位最多再变化半个单位半径，两端共享同一内环时取交集。
        lo[1] = np.maximum(lo[1], start + arc[0] * (slope - 0.5))
        hi[1] = np.minimum(hi[1], start + arc[0] * (slope + 0.5))
        # 原本向内张开的端口，保护一个半径内的控制环，再用一个半径平滑释放约束。
        # 制网器按两半轴分别作保形 Hermite 插值，站间不会低于相邻两站的下界。
        t = np.clip(2 - arc[:-1, None] / np.maximum(start, 1e-9), 0, 1)
        floor = np.minimum(start, ref[1:-1]) * t**2 * (3 - 2 * t)
        np.maximum(lo[1:-1], floor, out=lo[1:-1], where=slope > 0)
    if np.any(low > high):
        return None
    rows[:, 3:] = np.clip(rows[:, 3:], low, high)
    return {**patch, "sections": rows.tolist()}


def _balance(
    mesh: _Loft, obj: Instance, size: list[float], faces: np.ndarray, patch: Record
) -> Record:
    """将三轴包络差按沿线移动的局部基分给宽、厚两个半轴。只在重做时试算，原始端面不变。"""
    rows = np.asarray(patch["sections"], float)
    curve, tangent, arc = _interpolate(rows, patch["steps"])
    first, second = _frame(tangent, arc, mesh.axis, mesh.twist)
    axes = np.stack([first, second], axis=1)
    world = (axes * obj.scale) @ _rotation(obj.rotation).T
    weights = world**2
    weights /= weights.sum(axis=-1, keepdims=True)
    vertices = faces.reshape(-1, 3)
    extent = np.ptp(vertices, axis=0)
    # 先由控制环的两根世界半轴估算各轴占用。投影到某轴的半径是两分量的平方和开根号。
    centers = (curve[:, :3] * obj.scale) @ _rotation(obj.rotation).T + obj.position
    radii = np.linalg.norm(world * curve[:, 3:, None], axis=1)
    occupied = (centers + radii).max(axis=0) - (centers - radii).min(axis=0)
    expected = np.asarray(size) * np.median(extent / size)
    ratio = expected / np.maximum(occupied, 1e-9)
    factors = np.exp(weights[:: patch["steps"]] @ np.log(ratio))
    rows[1:-1, 3:] *= np.clip(factors[1:-1], 2 / 3, 1.5)
    # 已经偏大的轴不继续外扩。按单侧余量反解主要半径的容许值，保留另一轴对截面的贡献。
    relative = extent / size
    room = np.minimum(centers - vertices.min(axis=0), vertices.max(axis=0) - centers)
    sampled = _interpolate(rows, patch["steps"])[0]
    limits = np.ones_like(rows[:, 3:])
    for dim in np.flatnonzero(relative > 1.5 * relative.min()):
        for primary in (0, 1):
            other = 1 - primary
            valid = np.flatnonzero(
                (weights[:, primary, dim] > 0.65) & (sampled[:, primary + 3] > 0)
            )
            cross = world[valid, other, dim] * sampled[valid, other + 3]
            cap = np.sqrt(np.maximum(0, room[valid, dim] ** 2 - cross**2)) / abs(
                world[valid, primary, dim]
            )
            gain = np.clip(cap / sampled[valid, primary + 3], 2 / 3, 1)
            # 过冲可能落在两站之间，两侧共同分摊，锁定首尾接合面。
            for offset in (0, patch["steps"] - 1):
                np.minimum.at(limits[:, primary], (valid + offset) // patch["steps"], gain)
    rows[1:-1, 3:] *= limits[1:-1]
    return {**patch, "sections": rows.tolist()}


def lathe_change(
    mesh: _Lathe, obj: Instance, axis: list[float], sections: list[list[float]]
) -> Record | None:
    """按世界轴正向的冻结宽度修正实心回转外壁。保留极点、端环、最大外径及每环高度。"""
    vector = np.asarray(axis, float)
    vector /= np.linalg.norm(vector)
    alignment = float(vector @ _rotation(obj.rotation)[:, 1])
    if abs(alignment) < 1 - 1e-7 or any(mesh.lean or ()):
        return None
    points = np.asarray(mesh.profile)
    # 同高的极点与端环构成平盖，跳过极点。内壁折返、台阶和内部断轴不能当作单值母线。
    start = int(points[0, 0] == 0 and points[0, 1] == points[1, 1])
    stop = len(points) - int(points[-1, 0] == 0 and points[-1, 1] == points[-2, 1])
    radii, heights = points[start:stop].T
    if len(radii) < 3 or np.any(np.diff(heights) <= 0) or np.any(radii[1:-1] <= 0):
        return None
    u = (heights - heights[0]) / (heights[-1] - heights[0])
    stations, widths = np.asarray(sections).T
    if alignment < 0:
        stations, widths = 1 - stations[::-1], widths[::-1]
    knots = np.r_[0.0, stations, 1.0]
    peak = radii.max()
    # 轴对齐时，相对直径恰为相对半径。快速预筛后仍须用实际三角面复切，不能以插值结果验收。
    off = abs(np.interp(stations, u, radii) / peak - widths) > 0.23
    if np.min(np.diff(knots)) < 1e-5 or not off.any():
        return None
    baseline = probe_shape(_world(mesh, obj), axis, "long", sections, "none")
    if baseline["axis"]["angle"] > 30 or not baseline["issues"]:
        return None

    # 只释放超差站两侧至相邻站的区间。其余原环作为保形插值的边界，不改已合格的收尖和转折。
    def editable() -> np.ndarray:
        return ((u[:, None] > knots[:-2][off]) & (u[:, None] < knots[2:][off])).any(axis=1)

    edit = editable()
    if radii[~edit].max() < peak:
        # 若旧峰落在待修区，允许新峰移至设计的最宽站，不能把远处已合格的环整体放大。
        off[np.argmax(widths)] = True
        edit = editable()
    if not edit.any():
        return None
    x = np.r_[u[~edit], stations[off]]
    order = np.argsort(x)
    x = x[order]
    y = np.r_[radii[~edit], widths[off] * peak][order]
    if np.min(np.diff(x)) < 1e-7:
        return None
    # 原本向内张开的端部若首站反比端环还窄，不引入新的针状凹槽。沿下一个锚点接续。
    for sign in (1, -1):
        levels, controls = x[::sign], y[::sign]
        if off[::sign][0] and radii[::sign][1] > controls[0] and controls[1] <= controls[0]:
            if controls[2] <= controls[0]:
                return None
            t = (levels[1] - levels[0]) / (levels[2] - levels[0])
            controls[1] = controls[0] + t * (controls[2] - controls[0])
    candidate = profile_radii(x, y, u[edit])
    if radii[~edit].max() < peak:
        candidate *= peak / candidate.max()
    radii[edit] = candidate
    patch = {"profile": points.tolist()}
    fixed = _Lathe.model_validate({**mesh.model_dump(), **patch})
    measured = probe_shape(_world(fixed, obj), axis, "long", sections, "none")
    return None if measured["issues"] else patch


def profile_change(
    mesh: _Loft,
    obj: Instance,
    axis: list[float],
    sections: list[list[float]],
    size: list[float],
    *,
    initial: bool,
) -> Record | None:
    """仅对轴向可信、闭合且无折返的单个长轴件反解半径。失败保留原稿。"""
    if not mesh.caps or len(mesh.sections) == 2 and mesh.steps < 4:
        return None
    vector = np.asarray(axis, float)
    vector /= np.linalg.norm(vector)
    points = np.asarray(mesh.sections)
    centers = ((points[:, :3] * obj.scale) @ _rotation(obj.rotation).T + obj.position) @ vector
    lengths = np.diff(centers)
    if not (np.all(lengths > 1e-7) or np.all(lengths < -1e-7)):
        return None
    faces = _world(mesh, obj)
    baseline = probe_shape(faces, axis, "long", sections, "none")
    previous = baseline["axis"]["angle"]
    if previous is None or previous > 30:
        return None
    desired = np.asarray(sections)
    levels = desired[:, 0]
    actual = np.array([s["actual"] for s in baseline["sections"]])
    gaps = desired[:, 1] - actual
    if np.max(np.abs(gaps)) <= 0.23:
        return None
    along = faces @ vector
    u = (centers - along.min()) / baseline["length"]
    gain = desired[:, 1] / np.maximum(0.01, actual)
    projection = (_rotation(obj.rotation).T @ vector) * obj.scale / baseline["length"]
    inserted = _insert(mesh, u, levels, gaps, projection)
    options = [(points, _trial(points, u, levels, gain, mesh.steps))]
    if inserted:
        rows, positions, steps = inserted
        options.insert(0, (rows, _trial(rows, positions, levels, gain, steps)))
    prior_aspect = _aspect(faces, size)
    controls, first = options[0]
    if not initial and prior_aspect > 1.5 and first is not None:
        try:
            balanced = _balance(mesh, obj, size, faces, first)
        except ValueError:
            balanced = None
        options = [options[0], (controls, balanced)]
    best = None
    best_error = float(gaps @ gaps)
    best_aspect = prior_aspect
    for reference, raw in options[:1] if initial else options:
        if raw is None or (patch := _guard_transition(points, reference, raw)) is None:
            continue
        try:
            changed = _Loft.model_validate({**mesh.model_dump(), **patch})
            candidate = _world(changed, obj)
            aspect = _aspect(candidate, size)
            if len(candidate) > len(faces) or aspect > max(prior_aspect, 1.5) + 1e-6:
                continue
            result = probe_shape(candidate, axis, "long", sections, "none")
        except ValueError:
            continue
        error = np.abs(desired[:, 1] - [s["actual"] for s in result["sections"]])
        # 每站原先合格须仍合格。首稿只接受能消掉本件全部形态缺陷的方案。
        if result["axis"]["angle"] > 30 or (initial and result["issues"]):
            continue
        if np.any((np.abs(gaps) <= 0.23) & (error > 0.23)) or error.max() > np.max(np.abs(gaps)):
            continue
        value = float(error @ error)
        if value < best_error - 1e-8 or (
            best is not None and abs(value - best_error) <= 1e-8 and aspect < best_aspect
        ):
            best_error, best_aspect, best = value, aspect, patch
    return best
