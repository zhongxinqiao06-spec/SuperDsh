"""局部空间投影的程序材质。按可见像素批量采样，相机运动、镜面和主画面共用纹理坐标。"""

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageDraw

from toolkits.studio_chat.graphics import _font
from toolkits.studio_chat.scene_geometry import Floats, Geometry, Indices, Scene, _build, _rotation
from toolkits.studio_chat.scene_material_space import band_extents, material_frames, pattern_frames
from toolkits.studio_chat.surface_types import Surface


@dataclass(frozen=True)
class _Layer:
    surface: Surface
    objects: Indices
    inverse: Floats
    rotation: Floats
    origin: Floats
    color: Floats
    labels: tuple[Floats, Floats] | None
    scale: Floats
    extent: Floats
    height_stripes: NDArray[np.bool_] | None = None


SurfaceTable = list[_Layer]


def _label(text: str, vertical: bool) -> Floats:
    font = _font()
    count = len(text)
    image = Image.new("L", (40, 40 * count) if vertical else (40 * count, 40))
    draw = ImageDraw.Draw(image)
    for index, char in enumerate(text):
        x, y = (20, 20 + index * 40) if vertical else (20 + index * 40, 20)
        draw.text((x, y), char, fill=255, font=font, anchor="mm")
    return np.asarray(image, dtype=np.float32) / np.float32(255)


def prepare_surfaces(scene: Scene, geometry: Geometry | None = None) -> SurfaceTable:
    """把同一材质实例的逆变换和字形缓存到帧级，空场景不分配像素表。"""
    result = []
    # 旋转体和放样体的局部截面不一定落在单位立方体内。只对需要局部高度的材质建立范围表。
    bounds: dict[str, tuple[float, float]] = {}
    meshes = {mesh.id: mesh for mesh in scene.meshes}
    frames = material_frames(scene, geometry)
    bands = band_extents(scene, geometry, frames)
    patterns = pattern_frames(scene, geometry, frames)
    for mat in scene.materials:
        if not mat.surface:
            continue
        indices = [i for i, obj in enumerate(scene.objects) if obj.material == mat.id]
        if not indices:
            continue
        items = [scene.objects[i] for i in indices]
        rotations = np.array([_rotation(item.rotation) for item in items], np.float32)
        scale = np.array([item.scale for item in items], np.float32)
        origin = np.array([item.position for item in items], np.float32)
        height_stripes = None
        for row, idx in enumerate(indices):
            if idx in patterns:
                origin[row], scale[row] = patterns[idx]
                if mat.surface.kind == "stripes":
                    if height_stripes is None:
                        height_stripes = np.zeros(len(items), np.bool_)
                    height_stripes[row] = True
        lookup = np.full(len(scene.objects), -1, np.int32)
        lookup[indices] = np.arange(len(items))
        label = mat.surface.text if mat.surface.kind == "label" else None
        extent = np.empty((len(items), 2), np.float32)
        if mat.surface.kind == "band" and bands:
            extent[:] = [bands[int(frames[i])] for i in indices]
        elif mat.surface.kind in {"gradient", "band"}:
            for row, idx in enumerate(indices):
                item = items[row]
                if item.mesh not in bounds:
                    if geometry is None:
                        points, _ = _build(meshes[item.mesh])
                        y = points[:, :, 1]
                    else:
                        start, stop = np.searchsorted(geometry.owner, [idx, idx + 1])
                        points = geometry.triangles[start:stop]
                        y = (
                            (points - np.asarray(item.position, np.float32))
                            @ rotations[row, :, 1]
                            / item.scale[1]
                        )
                    bounds[item.mesh] = (float(y.min()), float(y.max()))
                extent[row] = bounds[item.mesh]
        result.append(
            _Layer(
                mat.surface,
                lookup[frames],
                rotations / scale[:, None, :],
                rotations,
                origin,
                (
                    (np.array(list(bytes.fromhex(mat.surface.color[1:])), np.float32) / 255) ** 2.2
                ).astype(np.float32),
                (_label(label, False), _label(label, True)) if label else None,
                scale,
                extent,
                height_stripes,
            )
        )
    return result


def _hash(x: Floats, y: Floats, key: Indices) -> Floats:
    # 无状态散列，时间、相机与光栅分块不改变同一位置的纹理。
    code = x.astype(np.int64) * 7919 + y.astype(np.int64) * 104729 + key
    code = (code ^ (code >> 16)) * 0x45D9F3B
    return (((code ^ (code >> 16)) * 2654435761) & 65535).astype(np.float32) * (1 / 65536)


def _noise(x: Floats, y: Floats, key: Indices) -> Floats:
    i, j = np.floor(x), np.floor(y)
    u, v = x - i, y - j
    u, v = u * u * (3 - 2 * u), v * v * (3 - 2 * v)
    a = _hash(i, j, key) * (1 - u) + _hash(i + 1, j, key) * u
    b = _hash(i, j + 1, key) * (1 - u) + _hash(i + 1, j + 1, key) * u
    return (a * (1 - v) + b * v).astype(np.float32, copy=False)


def _coverage(distance: Floats, half: float, width: Floats) -> Floats:
    # 周期带和像素足迹的交叠长度。远景跨越多个周期后收敛到区域平均覆盖率。
    width = np.clip(width, 1e-5, 1)
    left = np.maximum(-half, distance - width * 0.5)
    right = np.minimum(half, distance + width * 0.5)
    wrap = np.maximum(0, distance + width * 0.5 + half - 1)
    return np.divide(np.maximum(0, right - left) + wrap, width, dtype=np.float32).clip(0, 1)


def _mask(
    layer: _Layer, u: Floats, v: Floats, object_ids: Indices, du: Floats, dv: Floats, axis: Indices
) -> Floats:
    s = layer.surface
    if layer.labels:
        # 同一块牌匾以正面、侧面各自的实际长宽决定文字方向。
        width = layer.scale[object_ids, np.where(axis == 0, 2, 0)]
        height = layer.scale[object_ids, np.where(axis == 1, 2, 1)]
        vertical = height > width
        samples = []
        for glyph in layer.labels:
            h, w = glyph.shape
            # 按字形的实际比例内接，避免细长面上的文字横向或纵向拉伸。
            ratio = width * h / (height * w)
            a = ((u - 0.5) * np.maximum(1, ratio) + 0.5) * w - 0.5
            b = ((0.5 - v) * np.maximum(1, 1 / ratio) + 0.5) * h - 0.5
            a, b = np.clip(a, 0, w - 1), np.clip(b, 0, h - 1)
            i, j = a.astype(np.int32), b.astype(np.int32)
            fu, fv = a - i.astype(np.float32), b - j.astype(np.float32)
            ii, jj = np.minimum(i + 1, w - 1), np.minimum(j + 1, h - 1)
            samples.append(
                (glyph[j, i] * (1 - fu) + glyph[j, ii] * fu) * (1 - fv)
                + (glyph[jj, i] * (1 - fu) + glyph[jj, ii] * fu) * fv
            )
        # 边框以短边为标尺，避免长灯箱上沿过亮。窄侧壁保留金属外壳，不重复印字。
        short = np.minimum(width, height)
        rim = (
            np.minimum((0.5 - abs(u - 0.5)) * width, (0.5 - abs(v - 0.5)) * height) < 0.013 * short
        )
        label = np.maximum(np.where(vertical, samples[1], samples[0]), rim * 0.55)
        return np.where(axis == 2, label, 0).astype(np.float32)
    x, y = u * s.repeat[0], v * s.repeat[1]
    dx, dy = np.abs(x % 1 - 0.5), np.abs(y % 1 - 0.5)
    key = object_ids * 1009 + s.seed * 31
    wx = du * s.repeat[0]
    wy = dv * s.repeat[1]
    if s.kind == "grain":
        # 多尺度连续值噪声替代逐格常数；细节按像素足迹衰减，转动镜头时避免闪烁。
        value = np.full(len(x), 0.5, np.float32)
        for freq, gain in ((1, 0.6), (3.1, 0.32), (11, 0.23), (29, 0.16)):
            detail = _noise(x * freq, y * (1.6 * freq), key)
            value += gain * (detail - 0.5) * np.clip(1 - (wx + wy) * freq * 0.35, 0, 1)
        return np.clip(value, 0, 1) * s.density
    if s.kind == "stripes":
        return _coverage(dy, s.fill * 0.5, wy) * s.density
    noise = _hash(np.floor(x), np.floor(y), key)
    if s.kind == "dots":
        dist = np.hypot(dx, dy)
        inside = np.clip(
            (s.fill * 0.5 - dist) / np.maximum(1e-5, np.maximum(wx, wy)) + 0.5, 0, 1
        ).astype(np.float32)
        area = 0.25 * np.pi * s.fill**2
    else:
        inside = _coverage(dx, s.fill * 0.5, wx) * _coverage(dy, s.fill * 0.44, wy)
        area = 0.88 * s.fill**2
    active = (noise < s.density) * (0.35 + 0.65 * noise / max(0.001, s.density))
    if s.kind == "grid" and s.emission and s.repeat[1] >= 5:
        # 同一窗格上下有明暗，局部隔断使用像素覆盖过滤，远处收敛到平均能量。
        partition = _coverage(dx, 0.022, wx)
        slat = _coverage(np.abs((y * 6) % 1 - 0.5), 0.081, wy * 6)
        line = _coverage(np.abs((y + 0.15) % 1 - 0.5), 0.026, wy)
        shade = np.clip(1 - np.maximum(wx, wy) * 2, 0, 1)
        detail = (
            (1 - 0.84 * partition) * (1 - 0.34 * slat) * (1 - 0.61 * line) * (0.8 + 0.87 * (y % 1))
        )
        active *= 1 + shade * (detail - 1)
    fade = np.clip(np.maximum(wx, wy) - 0.55, 0, 1)
    return (inside * active * (1 - fade) + fade * (area * s.density * 0.675)).astype(np.float32)


def _height_gradient(axis: Floats, normal: Floats, ray: Floats) -> Floats:
    """在局部切平面上沿视线投影一像素，平顶和平底没有高度变化。"""
    nv = np.einsum("ij,ij->i", normal, ray)
    slope = np.einsum("ij,ij->i", axis, ray) / np.copysign(np.maximum(abs(nv), 0.08), nv)
    return np.linalg.norm(axis - slope[:, None] * normal, axis=1).astype(np.float32, copy=False)


def _band_mask(
    layer: _Layer,
    ids: Indices,
    height: Floats,
    at: NDArray[np.intp],
    n: Floats,
    footprint: Floats | None,
    view: Floats | None,
) -> Floats:
    """按静止局部高度裁出单条无缝环带，避免投影面在曲面转角处切换或重复。"""
    assert layer.surface.span is not None
    start, end = layer.surface.span
    low, high = layer.extent[ids].T
    span = high - low
    t = np.divide(height - low, span, out=np.full_like(height, 0.5), where=span > 1e-6)
    inside = ((t >= start) & (t <= end)).astype(np.float32)
    if footprint is None or view is None:
        return inside
    grad = _height_gradient(layer.rotation[ids, :, 1], n[at], view[at])
    width = footprint[at] * grad / np.maximum(span * layer.scale[ids, 1], 1e-8)
    lower = np.clip((start - t) / np.maximum(width, 1e-6) + 0.5, 0, 1) if start else 0
    upper = np.clip((end - t) / np.maximum(width, 1e-6) + 0.5, 0, 1) if end < 1 else 1
    return np.where((span > 1e-6) & (width > 1e-6), upper - lower, inside).astype(np.float32)


def shade_surfaces(
    surfaces: SurfaceTable,
    world: Floats,
    n: Floats,
    owner: Indices,
    albedo: Floats,
    emission: Floats,
    *,
    footprint: Floats | None = None,
    view: Floats | None = None,
    relief: Floats | None = None,
) -> tuple[Floats, Floats]:
    """按法线选取局部投影面，在线性光空间混合反射色和自发光。"""
    colors, lights = albedo.copy(), emission.copy()
    for layer in surfaces:
        lookup = layer.objects[owner]
        at = np.flatnonzero(lookup >= 0)
        ids = lookup[at]
        if not len(ids):
            continue
        p = np.einsum("ni,nij->nj", world[at] - layer.origin[ids], layer.inverse[ids])
        if layer.surface.kind == "band":
            amount = _band_mask(layer, ids, p[:, 1], at, n, footprint, view)[:, None]
            colors[at] += amount * (layer.color - colors[at])
            lights[at] += amount * (layer.surface.emission - lights[at])
            continue
        normals = np.einsum("ni,nij->nj", n[at], layer.rotation[ids])
        if layer.surface.kind == "gradient":
            low, high = layer.extent[ids].T
            ratio = np.clip((high - p[:, 1]) / np.maximum(high - low, 1e-6), 0, 1)
            side = 0.5 - 0.5 * normals[:, 1]
            t = np.where(
                high - low > 1e-6, ratio + 0.72 * ratio * (1 - ratio) * (side - ratio), side
            )
            amount = (t * t * (3 - 2 * t))[:, None]
            colors[at] += amount * (layer.color - colors[at])
            lights[at] += amount * (layer.surface.emission - lights[at])
            continue
        if layer.surface.kind == "radial":
            # 局部 Y 轴圆周坐标在首尾处连续，顺着真实曲面半径估计条带的像素投影。
            s = layer.surface
            period = s.repeat[0] / (2 * np.pi)
            theta = np.arctan2(p[:, 2], p[:, 0])
            phase = (theta * period) % 1 - 0.5
            distance = np.abs(phase)
            radial_step = np.hypot(p[:, 0] * layer.scale[ids, 2], p[:, 2] * layer.scale[ids, 0])
            width = np.zeros_like(phase)
            if footprint is not None and view is not None:
                facing = np.maximum(0.12, abs(np.einsum("ij,ij->i", n[at], view[at])))
                width = (footprint[at] * period / np.maximum(1e-6, radial_step * facing)).astype(
                    np.float32
                )
            amount = _coverage(distance.astype(np.float32), s.fill * 0.5, width)[:, None]
            colors[at] += amount * (layer.color - colors[at])
            lights[at] += amount * (s.emission - lights[at])
            # 条纹两边沿法线弯折，细沟随入射角产生明暗与高光，远景平滑收敛。
            edge = distance - 0.5 * s.fill
            slope = edge / np.maximum(0.038, width)
            groove = np.exp(-(slope**2)) * np.clip(1 - 1.8 * width, 0, 1) * s.density
            colors[at] *= 1 - 0.44 * groove[:, None]
            if relief is not None:
                tangent = (
                    -np.sin(theta)[:, None] * layer.rotation[ids, :, 0]
                    + np.cos(theta)[:, None] * layer.rotation[ids, :, 2]
                )
                relief[at] += tangent * (np.sign(phase) * groove * slope * 0.79)[:, None]
            continue
        axis = np.abs(normals).argmax(axis=1).astype(np.int32)
        sign = np.sign(normals[np.arange(len(ids)), axis])
        u = np.where(axis == 0, -p[:, 2], p[:, 0]) * sign + 0.5
        v = np.where(axis == 1, -p[:, 2], p[:, 1]) + 0.5
        du, dv = np.zeros_like(u), np.zeros_like(v)
        if footprint is not None and view is not None:
            # 局部纹理坐标的屏幕微分随投影距离、实例缩放与斜视角改变。
            direction = np.einsum("ni,nij->nj", view[at], layer.rotation[ids])
            normal_view = np.maximum(0.08, abs(np.einsum("ij,ij->i", direction, normals)))
            uv_x, uv_y = np.where(axis == 0, 2, 0), np.where(axis == 1, 2, 1)

            tilt = direction / normal_view[:, None]
            span = (footprint[at, None] * np.sqrt(1 + tilt**2) / layer.scale[ids]).astype(
                np.float32
            )
            du, dv = span[np.arange(len(ids)), uv_x], span[np.arange(len(ids)), uv_y]
        if layer.height_stripes is not None:
            # 同一材质可能也用于普通盒子，只有非单位曲面的横带沿局部 Y 连续绕行。
            use = layer.height_stripes[ids]
            v[use] = p[use, 1] + 0.5
            if footprint is not None and view is not None:
                grad = _height_gradient(layer.rotation[ids[use], :, 1], n[at[use]], view[at[use]])
                dv[use] = footprint[at[use]] * grad / layer.scale[ids[use], 1]
        amount = _mask(layer, u, v, ids, du, dv, axis)[:, None]
        if layer.surface.kind in {"grid", "label"} and layer.surface.emission > 0:
            # 镂空发光图案的衬底应保留暗部。底面与图案同时高亮时压低均匀的底面能量。
            base_power = np.minimum(lights[at], layer.surface.emission)
            damping = 1 / (1 + 12 * base_power**2)
            colors[at] *= np.sqrt(damping)
            lights[at] *= damping
        if (
            layer.surface.kind == "grid"
            and layer.surface.emission
            and layer.surface.repeat[1] >= 5
            and footprint is not None
            and view is not None
        ):
            # 同一材质的各个窗格仍有暖冷光差，色差随投影尺寸衰减，不随时间闪烁。
            # 离线材质采样没有视点和屏幕微分时保留原本的颜色与发光量契约。
            cols, rows = layer.surface.repeat
            key = ids * 779 + layer.surface.seed
            tint = _hash(np.floor(u * cols), np.floor(v * rows), key + 1627)
            tint = np.clip(1 - np.maximum(du * cols, dv * rows), 0, 1) * (tint - 0.5)
            varied = layer.color * (1 + tint[:, None] * np.array([1.02, 0.17, -0.96], np.float32))
            colors[at] += amount * (varied - colors[at])
        else:
            colors[at] += amount * (layer.color - colors[at])
        lights[at] += amount * (layer.surface.emission - lights[at])
        if relief is not None and layer.surface.kind == "grid":
            # 框格的窄倒角采用纹理法线，未点亮的格子也保留接缝与光照方向。
            s = layer.surface
            for uv, delta, repeat, coord, flip in (
                (u, du, s.repeat[0], np.where(axis == 0, 2, 0), sign * np.where(axis == 0, -1, 1)),
                (v, dv, s.repeat[1], np.where(axis == 1, 2, 1), 1),
            ):
                phase = (uv * repeat + 0.5) % 1 - 0.5
                width = delta * repeat
                t = phase / np.maximum(0.044, width)
                seam = np.exp(-(t**2)) * np.clip(1 - 2 * width, 0, 1)
                colors[at] *= 1 - 0.39 * seam[:, None]
                relief[at] += layer.rotation[ids, :, coord] * (0.47 * t * seam * flip)[:, None]
    return colors, lights
