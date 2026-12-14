"""透视投影与正交阴影共用的软件深度光栅器。只在固定大小批次中展开候选像素。"""

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from toolkits.studio_chat.scene_geometry import Floats, Geometry, Indices, Scene, unit

_NEAR = 0.015
_BATCH = 131072
_MAX_CANDIDATES = 48_000_000


@dataclass(frozen=True)
class Frame:
    """相机及其可见性缓冲。空白像素面索引为 -1，水平水面为 -2。"""

    width: int
    height: int
    visible: Geometry
    projected: Floats
    depth: Floats
    face: Indices
    eye: Floats
    axes: Floats
    focal: float
    rest: Geometry | None = None

    def rays(self, pixels: Indices) -> Floats:
        """采样点到相机的逆投影，方向向量的前向分量恰为 1。"""
        u = ((pixels % self.width).astype(np.float32) + 0.5 - self.width * 0.5) / self.focal
        v = (self.height * 0.5 - 0.5 - (pixels // self.width).astype(np.float32)) / self.focal
        return (
            self.axes[:, 2] + self.axes[:, 0] * u[:, None] + self.axes[:, 1] * v[:, None]
        ).astype(np.float32, copy=False)


def basis(direction: Floats) -> Floats:
    """支持垂直俯拍。在极轴处切换辅助上向量，防止叉积退化。"""
    up = [0, 1, 0] if abs(direction[1]) < 0.9999 else [0, 0, -1]
    right = unit(np.cross(direction, np.array(up, np.float32)))
    return np.stack((right, np.cross(right, direction), direction), axis=1)


def _clip(geom: Geometry, depth: Floats, limit: float) -> Geometry:
    inside = depth >= limit
    if inside.all():
        return geom
    count = inside.sum(axis=1)
    keep = count == 3
    triangles, normals, owners = [geom.triangles[keep]], [geom.normals[keep]], [geom.owner[keep]]
    # 近裁切面或镜面切开三角形后，交点共用同一世界位置与法线插值。
    for n in (1, 2):
        idx = np.flatnonzero(count == n)
        if not len(idx):
            continue
        pivot = (inside[idx] == (n == 1)).argmax(axis=1)
        order = (pivot[:, None] + np.arange(3)) % 3
        verts = geom.triangles[idx[:, None], order]
        norms = geom.normals[idx[:, None], order]
        z = depth[idx[:, None], order]
        factor = ((limit - z[:, :1]) / (z[:, 1:] - z[:, :1]))[:, :, None]
        for data, buf in ((verts, triangles), (norms, normals)):
            intersections = data[:, :1] + (data[:, 1:] - data[:, :1]) * factor
            if n == 1:
                buf.append(np.concatenate((data[:, :1], intersections), axis=1))
            else:
                buf.append(np.concatenate((intersections[:, :1], data[:, 1:]), axis=1))
                buf.append(np.stack((intersections[:, 0], data[:, 2], intersections[:, 1]), axis=1))
        owners.extend([geom.owner[idx]] * n)
    return Geometry(np.concatenate(triangles), np.concatenate(normals), np.concatenate(owners))


def _triangle_area(t: Floats) -> Floats:
    return (t[:, 1, 1] - t[:, 2, 1]) * (t[:, 0, 0] - t[:, 2, 0]) + (t[:, 2, 0] - t[:, 1, 0]) * (
        t[:, 0, 1] - t[:, 2, 1]
    )


def _weights(t: Floats, x: Indices, y: Indices) -> tuple[Floats, Floats, Floats]:
    # 采样点在像素中心，用带符号的重心坐标同时支持两种绕序。
    xx = x.astype(np.float32) + 0.5 - t[:, 2, 0]
    yy = y.astype(np.float32) + 0.5 - t[:, 2, 1]
    area = _triangle_area(t)
    a = ((t[:, 1, 1] - t[:, 2, 1]) * xx + (t[:, 2, 0] - t[:, 1, 0]) * yy) / area
    b = ((t[:, 2, 1] - t[:, 0, 1]) * xx + (t[:, 0, 0] - t[:, 2, 0]) * yy) / area
    return (
        a.astype(np.float32, copy=False),
        b.astype(np.float32, copy=False),
        (1 - a - b).astype(np.float32, copy=False),
    )


def _boxes(t: Floats, width: int, height: int) -> tuple[Indices, Indices]:
    # 先裁包围框再计算候选总数。拒绝大量全屏重叠面，不能只限制三角形数量。
    lo = np.ceil(t[:, :, :2].min(axis=1) - 0.5)
    hi = np.floor(t[:, :, :2].max(axis=1) - 0.5)
    minimum = np.clip(lo, 0, (width, height)).astype(np.int32)
    maximum = np.clip(hi, -1, (width - 1, height - 1)).astype(np.int32)
    dims = np.maximum(0, maximum - minimum + 1)
    dims[abs(_triangle_area(t)) < 1e-7] = 0
    return minimum, dims


def raster_bounds(t: Floats, width: int, height: int) -> tuple[Indices, Indices]:
    """计算每个投影三角形的左闭右开采样区间。预算在区分透明面之前统一检查。"""
    minimum, dims = _boxes(t, width, height)
    if int((dims[:, 0] * dims[:, 1]).sum(dtype=np.int64)) > _MAX_CANDIDATES:
        raise ValueError("场景过度重叠，请减少重叠面或降低采样与输出尺寸")
    return minimum, minimum + dims


def _strips(t: Floats, minimum: Indices, dims: Indices) -> tuple[Indices, Indices, Indices]:
    """斜长三角形的大包围框超限时按水平带收紧。保留原重心与深度，限制带数和候选总量。"""
    if int((dims[:, 0].astype(np.int64) * dims[:, 1]).sum()) > 2 * _MAX_CANDIDATES:
        raise ValueError("场景过度重叠，条带预算不足")
    # 大量细长构件在高清输出时会耗尽条带数。逐步合并相邻水平带，不改变原像素、
    # 面顺序或深度，展开前仍须通过同一批次数与候选像素总量上限。
    for step in (8, 12, 16, 24, 32):
        rows = (dims[:, 1] + step - 1) // step
        rows[dims[:, 0] == 0] = 0
        if step == 8 and rows.max(initial=0) > _BATCH:
            raise ValueError("场景过度重叠，单面条带超限")
        if int(rows.sum()) <= _BATCH:
            break
    else:
        raise ValueError("场景过度重叠，条带预算不足")
    index = np.repeat(np.arange(len(t), dtype=np.int32), rows)
    offsets = np.repeat(np.cumsum(rows) - rows, rows)
    delta = ((np.arange(len(index)) - offsets) * step).astype(np.int32)
    origin = minimum[index].copy()
    origin[:, 1] += delta
    size = dims[index].copy()
    size[:, 1] = np.minimum(step, size[:, 1] - delta)
    x = t[index, :, 0].astype(float)
    y = t[index, :, 1].astype(float)
    # 对每条边取带内参数区间的两个端点。包含像素中心以外的余量以保护边界舍入。
    lo = origin[:, 1, None] - 0.5
    hi = lo + size[:, 1, None] + 1
    y2 = np.roll(y, 1, axis=1)
    dx = np.roll(x, 1, axis=1) - x
    intersects = (np.minimum(y, y2) <= hi) & (np.maximum(y, y2) >= lo)
    dy = np.where(y2 == y, 1, y2 - y)
    a = np.where(y2 == y, x, x + dx * np.clip((lo - y) / dy, 0, 1))
    b = np.where(y2 == y, x + dx, x + dx * np.clip((hi - y) / dy, 0, 1))
    left = np.where(intersects, np.minimum(a, b), np.inf).min(axis=1)
    right = np.where(intersects, np.maximum(a, b), -np.inf).max(axis=1)
    low = origin[:, 0]
    high = low + size[:, 0]
    start = np.clip(np.floor(left) - 1, low, high).astype(np.int32)
    end = np.clip(np.ceil(right) + 1, low, high).astype(np.int32)
    size[:, 0] = np.maximum(0, end - start)
    origin[:, 0] = start
    if int((size[:, 0] * size[:, 1]).sum()) > _MAX_CANDIDATES:
        raise ValueError("场景过度重叠，请减少重叠面或降低采样与输出尺寸")
    return index, origin, size


def fragments(
    t: Floats, width: int, minimum: Indices, dims: Indices
) -> Iterator[tuple[Indices, Floats, Indices]]:
    """在给定包围框内逐批生成屏幕地址、深度与面编号，供深度测试和透明分层共用。"""
    spans = dims[:, 0] * dims[:, 1]
    ends = np.cumsum(spans, dtype=np.int64)
    total = int(ends[-1]) if len(ends) else 0
    if total > _MAX_CANDIDATES:
        raise ValueError("场景过度重叠，请减少重叠面或降低采样与输出尺寸")
    offsets = ends.astype(np.int32) - spans
    for offset in range(0, total, _BATCH):
        sequence = np.arange(offset, min(total, offset + _BATCH), dtype=np.int32)
        f = np.searchsorted(ends, sequence, side="right").astype(np.int32)
        local = sequence - offsets[f]
        x = minimum[f, 0] + local % dims[f, 0]
        y = minimum[f, 1] + local // dims[f, 0]
        verts = t[f]
        a, b, c = _weights(verts, x, y)
        valid = (a >= -1e-6) & (b >= -1e-6) & (c >= -1e-6)
        # 位于边缘的舍入误差不能反转近、远顶点的深度次序。
        np.maximum(a, 0, out=a)
        np.maximum(b, 0, out=b)
        np.maximum(c, 0, out=c)
        scores = (a * verts[:, 0, 2] + b * verts[:, 1, 2] + c * verts[:, 2, 2])[valid]
        pixels = (y * width + x)[valid]
        yield pixels, scores, f[valid]


def _raster(
    t: Floats, width: int, height: int, solid: np.ndarray | None = None
) -> tuple[Floats, Indices]:
    minimum, dims = _boxes(t, width, height)
    mapping = None
    if int((dims[:, 0] * dims[:, 1]).sum(dtype=np.int64)) > _MAX_CANDIDATES:
        mapping, minimum, dims = _strips(t, minimum, dims)
        t = t[mapping]
        if solid is not None:
            solid = solid[mapping]
    if solid is not None:
        dims[~solid] = 0
    depth = np.full(width * height, -np.inf, np.float32)
    face = np.full(width * height, -1, np.int32)
    for pixels, scores, indices in fragments(t, width, minimum, dims):
        np.maximum.at(depth, pixels, scores)
        winners = scores == depth[pixels]
        face[pixels[winners]] = indices[winners] if mapping is None else mapping[indices[winners]]
    return depth, face


def _water_depth(frame: Frame, level: float, bounds: list[float] | None) -> None:
    # 光线与水平面的交点也参与深度测试，水下几何、前景和有限水岸有一致的可见性。
    dy = level - float(frame.eye[1])
    if abs(dy) < 1e-6:
        return
    # 相机接近俯视时辅助上轴会切换，必须同时考虑横向和纵向分量。
    for start in range(0, len(frame.face), 65536):
        stop = min(len(frame.face), start + 65536)
        target = slice(start, stop)
        rays = frame.rays(np.arange(start, stop, dtype=np.int32))
        inv = rays[:, 1] / dy
        # 共面水底的有限精度误差按水面优先处理，防止交错条纹。
        visible = (inv > 1e-7) & (inv <= 1 / _NEAR) & (inv * 1.00005 >= frame.depth[target])
        if bounds:
            x0, z0, x1, z1 = bounds
            points = frame.eye + rays / np.maximum(inv[:, None], 1e-7)
            visible &= (
                (points[:, 0] >= x0)
                & (points[:, 0] <= x1)
                & (points[:, 2] >= z0)
                & (points[:, 2] <= z1)
            )
        frame.face[target][visible] = -2
        frame.depth[target][visible] = inv[visible]


def project(
    scene: Scene,
    geometry: Geometry,
    *,
    mirror_y: float | None = None,
    rest: Geometry | None = None,
    opacity: Floats | None = None,
) -> Frame:
    """生成相机深度与物体归属缓冲，不必对被遮挡样本做材质计算。"""
    factor = 2 if scene.samples == 4 and mirror_y is None else 1
    width, height = scene.width * factor, scene.height * factor
    eye = np.array(scene.camera.eye, np.float32)
    front = unit(np.array(scene.camera.target, np.float32) - eye)
    axes = basis(front)
    if mirror_y is not None:
        # 反射相机的位置及完整正交基一起翻转，保留原始左右关系。剔除镜面另一侧的几何。
        sign = 1 if eye[1] >= mirror_y else -1
        distance = sign * (geometry.triangles[:, :, 1] - mirror_y)
        geometry = _clip(geometry, distance, 1e-5)
        if rest is not None:
            rest = _clip(rest, distance, 1e-5)
        eye[1] = 2 * mirror_y - eye[1]
        axes[1, :] *= -1
    depth = ((geometry.triangles - eye) @ axes[:, 2]).astype(np.float32, copy=False)
    geom = _clip(geometry, depth, _NEAR)
    if rest is not None:
        # 变形前后的三角形沿完全一致的边参数裁剪，保留纹理与曲面的对应。
        rest = _clip(rest, depth, _NEAR)
    camera = ((geom.triangles - eye) @ axes).astype(np.float32, copy=False)
    focal = float(height / (2 * np.tan(np.deg2rad(scene.camera.fov) * 0.5)))
    camera[:, :, 2] = 1 / np.maximum(camera[:, :, 2], _NEAR)
    camera[:, :, 0] = width / 2 + camera[:, :, 0] * focal * camera[:, :, 2]
    camera[:, :, 1] = height / 2 - camera[:, :, 1] * focal * camera[:, :, 2]
    depth, face = _raster(
        camera, width, height, None if opacity is None else opacity[geom.owner] >= 1
    )
    frame = Frame(width, height, geom, camera, depth, face, eye, axes, focal, rest)
    if mirror_y is None and scene.effects and scene.effects.water:
        water = scene.effects.water
        _water_depth(frame, water.level, water.bounds)
    return frame


def fragment_data(
    frame: Frame, pixels: Indices, layer: tuple[Indices, Floats] | None = None
) -> tuple[Floats, Floats, Indices, Floats, Floats]:
    """屏幕重心坐标先除以投影深度再归一化，重建真实片元位置和表面法线。"""
    f, depth = (frame.face[pixels], frame.depth[pixels]) if layer is None else layer
    t = frame.projected[f]
    weights = np.stack(_weights(t, pixels % frame.width, pixels // frame.width), axis=1)
    np.maximum(weights, 0, out=weights)
    weights *= t[:, :, 2] / depth[:, None]
    world = np.einsum("ij,ijk->ik", weights, frame.visible.triangles[f])
    normals = np.einsum("ij,ijk->ik", weights, frame.visible.normals[f])
    normal = unit(normals)
    if frame.rest is None:
        return world, normal, frame.visible.owner[f], world, normal
    bind = np.einsum("ij,ijk->ik", weights, frame.rest.triangles[f])
    bind_n = unit(np.einsum("ij,ijk->ik", weights, frame.rest.normals[f]))
    return world, normal, frame.visible.owner[f], bind, bind_n


def soften_contours(frame: Frame, output: NDArray[np.uint8]) -> None:
    """单采样预览只混合轮廓的阶梯拐角；直线、内部材质和单像素细线保留原样。"""
    owner = frame.face.copy()
    owner[owner < 0] = -1
    solid = owner >= 0
    owner[solid] = frame.visible.owner[owner[solid]]
    w = frame.width
    canvas = output.reshape(-1, 3)
    source = canvas.copy()
    for start in range(w + 1, len(owner) - w - 1, 65536):
        idx = np.arange(start, min(start + 65536, len(owner) - w - 1), dtype=np.int32)
        center = owner[idx]
        left, right = owner[idx - 1], owner[idx + 1]
        u, d = owner[idx - w], owner[idx + w]
        corner = (
            ((left == center) ^ (right == center))
            & ((u == center) ^ (d == center))
            & (idx % w > 0)
            & (idx % w < w - 1)
        )
        at = idx[corner]
        if not len(at):
            continue
        across = at + np.where(left[corner] == owner[at], 1, -1)
        down = at + np.where(u[corner] == owner[at], w, -w)
        canvas[at] = (6 * source[at].astype(np.uint16) + source[across] + source[down] + 4) // 8


@dataclass(frozen=True)
class ShadowMap:
    """光空间中保存距定向光最近的深度。采样时按接收面斜率补偿自遮挡。"""

    axes: Floats
    scale: float
    shift: Floats
    depth: Floats
    translucent: tuple[Floats, Floats] | None = None

    @classmethod
    def create(
        cls, geom: Geometry, direction: Floats, size: int, opacity: Floats | None = None
    ) -> "ShadowMap":
        """保留不透明遮挡，透明投影用光源方向最近界面近似，避免整片玻璃投下实心暗影。"""
        axes = basis(direction)
        points = geom.triangles @ axes
        xy = points[:, :, :2].reshape(-1, 2)
        lo, hi = xy.min(axis=0), xy.max(axis=0)
        scale = (size - 4) / max(1e-6, float((hi - lo).max()))
        shift = (size * 0.5 - (hi + lo) * (0.5 * scale)).astype(np.float32, copy=False)
        points[:, :, :2] = points[:, :, :2] * scale + shift
        solid = None if opacity is None else opacity[geom.owner] >= 1
        depth, _ = _raster(points, size, size, solid)
        translucent = None
        if solid is not None and opacity is not None:
            sheet, face = _raster(points, size, size, ~solid)
            transmission = np.ones_like(sheet)
            valid = face >= 0
            transmission[valid] = 1 - opacity[geom.owner[face[valid]]]
            translucent = (sheet, transmission)
        return cls(axes, scale, shift, depth.reshape(size, size), translucent)

    def visibility(self, positions: Floats, normals: Floats) -> Floats:
        """九邻域深度比较。二次 B 样条权重在阴影图像素交界处保持连续。"""
        rays = positions @ self.axes
        uv = rays[:, :2] * self.scale + self.shift - 0.5
        normal = normals @ self.axes
        # 低角度平行光下地面深度每纹素的变化可远大于 4。按真实切平面修正，
        # 仅在几乎平行的掠射面上限制跨度，避免地表周期性地自遮挡。
        slopes = normal[:, :2] / np.maximum(normal[:, 2:], 0.04)
        center = np.clip(np.floor(uv + 0.5), 1, len(self.depth) - 2).astype(np.int32)
        fraction = np.clip(uv - center.astype(np.float32), -0.5, 0.5)
        kernel = (0.5 * (0.5 - fraction) ** 2, 0.75 - fraction**2, 0.5 * (0.5 + fraction) ** 2)
        weight = np.zeros(len(uv), np.float32)
        # 先算中心采样的平面深度，再按偏移增量比较九次。
        slopes /= self.scale
        base = rays[:, 2] + 0.28 / self.scale + np.einsum("ij,ij->i", fraction, slopes)
        depth = self.depth.reshape(-1)
        address = center[:, 1] * len(self.depth) + center[:, 0]
        for i in (-1, 0, 1):
            row = base - i * slopes[:, 0]
            for j in (-1, 0, 1):
                sample = address + (j * len(self.depth) + i)
                nearest = depth[sample]
                light_z = row - j * slopes[:, 1]
                lit = light_z >= nearest
                if self.translucent is not None:
                    sheet, transmission = self.translucent
                    lit = lit * np.where(light_z < sheet[sample], transmission[sample], 1)
                weight += lit * kernel[i + 1][:, 0] * kernel[j + 1][:, 1]
        return np.clip(weight, 0, 1)
