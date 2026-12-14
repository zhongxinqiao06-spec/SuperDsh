"""在原始放样协议内修复内弯反折，并在真实三角面上连续定位分枝。"""

import numpy as np

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _build, _Loft
from toolkits.studio_chat.scene_patch import patch_mesh


def fair_panel(
    grid: list[list[list[float]]], steps: int, thickness: float = 0
) -> list[list[list[float]]]:
    """优先修复交叉参数线，保留全部原始空间点。厚度无法保留时回到已验证的中面。"""
    try:
        patch_mesh(grid, steps, thickness)
        return grid
    except ValueError as error:
        if "反折" not in str(error) and "折叠边" not in str(error):
            raise
        # 控制点互异但参数顺序错误也会使一阶导数归零。真正重复的控制点仍拒绝。
        if "折叠边" in str(error):
            controls = np.asarray(grid, float).reshape(-1, 3)
            if len(np.unique(controls, axis=0)) != len(controls):
                raise
    fallback = None
    if thickness > 0:
        try:
            patch_mesh(grid, steps, 0.0)
            fallback = grid
            # 轻微过厚无需调整控制网，原有逐级衰减厚度即可消除法向偏置带来的自交。
            patch_mesh(grid, steps, thickness * 0.5)
            return grid
        except ValueError:
            pass
    points = np.asarray(grid, float)
    for axis in (0, 1):
        centers = points.mean(axis=1 - axis)
        direction = centers[-1] - centers[0]
        # 仅当中心序列在首尾方向发生往返时才尝试排序，不拆散完整的边界控制线。
        order = np.argsort(centers @ direction, kind="stable")
        if np.all(np.diff(order) > 0):
            continue
        points = np.take(points, order, axis=axis)
        try:
            patch_mesh(points.tolist(), steps, thickness)
            return points.tolist()
        except ValueError:
            continue
    # 多行交叉时，在控制网的局部主平面重排参数线。三维位置不动，
    # 原始高度起伏与厚度一起进入双层壳验证，候选需具有一致朝向。
    points = np.asarray(grid, float)
    cloud = points.reshape(-1, 3)
    _, values, axes = np.linalg.svd(cloud - cloud.mean(axis=0), full_matrices=False)
    if values[1] < 1e-6 or len(np.unique(cloud, axis=0)) != len(cloud):
        if fallback is not None:
            return fallback
        raise ValueError("曲面反折或控制点重合，不能恢复")
    choice = None
    best = np.inf
    # 狭长或接近圆形的控制网在主方向附近也可能重叠，有限旋转参数轴再检验。
    for theta in np.arange(8) * (np.pi / 8):
        a, b = np.cos(theta), np.sin(theta)
        axis, other = a * axes[0] + b * axes[1], -b * axes[0] + a * axes[1]
        if (points[-1] - points[0]).mean(axis=0) @ axis < 0:
            axis = -axis
        if (points[:, -1] - points[:, 0]).mean(axis=0) @ other < 0:
            other = -other
        rows = cloud[np.argsort(cloud @ axis, kind="stable")].reshape(points.shape)
        columns = np.argsort(rows @ other, axis=1, kind="stable")
        ordered = np.take_along_axis(rows, columns[:, :, None], axis=1)
        for fraction in (1.0, 0.5, 0.25) if thickness else (1.0,):
            try:
                _, shading = patch_mesh(ordered.tolist(), steps, thickness * fraction)
            except ValueError:
                continue
            orientation = shading[: 2 * steps * steps] @ np.cross(axis, other)
            if orientation.min() <= 0:
                continue
            cost = float(
                np.linalg.norm(ordered - points) / np.linalg.norm(values) + 4 * (1 - fraction)
            )
            if cost < best:
                best, choice = cost, ordered.tolist()
            break
    if choice is not None:
        return choice
    if fallback is not None:
        return fallback
    raise ValueError("曲面反折，请减少厚度或调整控制点")


def align_rail(part: Record) -> Record:
    """只在严格编译拒绝翻转时，先恢复同向边界，再逐级消除内部控制对的回折。"""
    from toolkits.studio_chat.craft_rail import Rail, loft_rail

    rail = Rail.model_validate(part)
    pairs = np.array(rail.edges, float)
    for left, right in zip(pairs[:-1], pairs[1:], strict=True):
        if (left[1] - left[0]) @ (right[1] - right[0]) < 0:
            right[:] = right[::-1].copy()
    guide = np.linspace(pairs[0], pairs[-1], len(pairs))
    for gain in (0.0, 0.25, 0.5, 0.75, 0.875, 0.9375):
        try:
            return loft_rail({**part, "edges": (pairs + gain * (guide - pairs)).tolist()})
        except ValueError:
            continue
    raise ValueError("左右边界翻转，按同向排列")


def surface_anchor(
    faces: np.ndarray, normals: np.ndarray, root: np.ndarray, growth: np.ndarray, span: float
) -> tuple[np.ndarray, np.ndarray]:
    """逐面求点到三角形的最近点，重心插值顶点法线，消除跨网格边界的整圈跳动。"""
    a, b, c = faces.transpose(1, 0, 2)
    u, v, w = b - a, c - a, root - a
    cross = np.cross(u, v)
    area = (cross * cross).sum(axis=1)
    # 垂足不在三角形内时，最近点必在闭边界上。逐边比较以免一次展开四倍网格。
    s = (np.cross(w, v) * cross).sum(axis=1) / area
    t = (np.cross(u, w) * cross).sum(axis=1) / area
    weights = np.column_stack([1 - s - t, s, t])
    dist = np.sum((s[:, None] * u + t[:, None] * v - w) ** 2, axis=1)
    dist[weights.min(axis=1) < 0] = np.inf
    for i in range(3):
        j = (i + 1) % 3
        start = faces[:, i]
        edge = faces[:, j] - start
        k = np.clip(((root - start) * edge).sum(axis=1) / (edge * edge).sum(axis=1), 0, 1)
        d = np.sum((start + k[:, None] * edge - root) ** 2, axis=1)
        take = d < dist
        weights[take] = 0
        weights[take, i], weights[take, j] = 1 - k[take], k[take]
        dist[take] = d[take]
    directions = np.einsum("ij,ijk->ik", weights, normals)
    directions /= np.maximum(np.linalg.norm(directions, axis=1, keepdims=True), 1e-12)
    score = np.sqrt(dist) + np.maximum(0, -directions @ growth) * span
    index = int(np.argmin(score))
    return weights[index] @ faces[index], directions[index]


def _defects(mesh: _Loft) -> tuple[int, np.ndarray]:
    """对比有向面积和逐顶点平滑法线，把不一致的面映射回控制区间。"""
    vertices, normals = _build(mesh)
    cross = np.cross(vertices[:, 1] - vertices[:, 0], vertices[:, 2] - vertices[:, 0])
    bad = np.flatnonzero(np.sum(cross * normals.mean(axis=1), axis=1) <= 0)
    if not len(bad):
        return 0, np.empty(0)
    # sweep 先输出所有下三角，再输出上三角。直接反解其编号，避免急弯内侧
    # 穿到轴线背面时最近点定位到另一段。圆端可能在原首尾外补一个极点。
    start = mesh.roundStart and mesh.sections[0][3] > 0
    end = mesh.roundEnd and mesh.sections[-1][3] > 0
    steps = max(4, mesh.steps) if mesh.roundStart or mesh.roundEnd else mesh.steps
    bands = (len(mesh.sections) - 1 + start + end) * steps
    pole = int(mesh.roundStart or mesh.sections[0][3] == 0)
    triangles = bad // mesh.segments
    ring = np.where(triangles < bands - pole, triangles + pole, triangles - bands + pole)
    return len(bad), np.unique(np.clip((ring + 0.5) / steps - start, 0, len(mesh.sections) - 1))


def fair_shell(mesh: Record) -> None:
    """仅对已反折的放样局部试修。控制点身份、首尾、截面数和滚转保持不变。"""
    source = _Loft.model_validate(mesh)
    count, indices = _defects(source)
    if not count:
        return
    rows = np.array(source.sections, float)
    # 先在反折区间平滑曲率，必要时按距离逐渐收小半轴。以实际投影前网格复测，
    # 反折数相同时优先保留原始截面与轴线，失败不覆盖已有造型。
    offset = np.min(np.abs(np.arange(len(rows))[:, None] - indices), axis=1)
    influence = np.exp(-0.5 * (offset / 1.2) ** 2)[:, None]
    displacement = np.zeros_like(rows[:, :3])
    displacement[1:-1] = np.diff(rows[:, :3], 2, axis=0) / 2
    best = count
    for smooth, shrink in ((0.25, 0), (0.5, 0), (0, 0.25), (0.35, 0.25), (0.6, 0.45)):
        alt = rows.copy()
        alt[:, :3] += influence * smooth * displacement
        alt[:, 3:] *= 1 - influence * shrink
        trial = alt.tolist()
        try:
            defects, _ = _defects(source.model_copy(update={"sections": trial}))
        except ValueError:
            continue
        if defects < best:
            best = defects
            mesh["sections"] = trial
            if not best:
                break
