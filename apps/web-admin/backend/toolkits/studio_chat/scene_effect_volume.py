"""有限光域内的体积散射，按解析弦长积分避免逐像素多步行进。"""

import numpy as np

from toolkits.studio_chat.scene_effect_light import linear, transmission
from toolkits.studio_chat.scene_effects import Fog, PointLight
from toolkits.studio_chat.scene_geometry import Floats, Indices
from toolkits.studio_chat.scene_raster import Frame, ShadowMap


def atmosphere(background: Floats, frame: Frame, fog: Fog, sun: Floats, sun_rgb: Floats) -> Floats:
    """背景光按相机世界朝向散射，镜像机位沿实际反射方向取天光。"""
    if not fog.density:
        return background
    medium = linear(fog.color)
    result = background.reshape(-1, 3)
    for start in range(0, len(frame.face), 65536):
        ids = np.flatnonzero(frame.face[start : start + 65536] == -1).astype(np.int32) + start
        if not ids.size:
            continue
        rays = frame.rays(ids)
        direction = np.divide(rays, np.linalg.norm(rays, axis=1)[:, None], dtype=np.float32)
        altitude = direction[:, 1:2]
        mu = np.clip(direction @ sun, -1, 1)[:, None]
        # 近地平线的光程更长。密度取解析高度积分，避免俯视和仰视共享一条假地平线。
        distance = 12 / (0.12 + np.maximum(0, altitude))
        end = (frame.eye + direction * distance).astype(np.float32)
        haze = 1 - transmission(fog, frame.eye, end)
        # 天空仅处理宽角散射，前向散射随下方实物共用的视线积分计算。
        phase = 0.75 + 0.75 * mu**2
        inscatter = medium * (1 + sun_rgb * phase * 0.17)
        result[ids] += haze * (inscatter - result[ids])
    return background


def _sun_visibility(
    shadow: ShadowMap, eye: Floats, segment: Floats, optical_depth: Floats
) -> Floats:
    """在主光空间沿整条可见雾段采样。远处雾段按透射衰减，图外视作无遮挡。"""
    # 正交变换可与插值交换，避免逐步重建世界点和完整的表面阴影核。
    start = eye @ shadow.axes
    span = segment @ shadow.axes
    center = start[:2] * shadow.scale + shadow.shift - 0.5
    span[:, :2] *= shadow.scale
    size = len(shadow.depth)
    distance = shadow.depth.reshape(-1)
    sunlit = np.zeros(len(segment), np.float32)
    total = np.zeros_like(sunlit)
    # 分段中点积分，双线性插值四邻域可见性以压低相机运动时的锯齿。
    for i_sample in range(6):
        t = (i_sample + 0.5) / 6
        x = center[0] + t * span[:, 0]
        y = center[1] + t * span[:, 1]
        z = start[2] + t * span[:, 2] + 0.25 / shadow.scale
        inside = (x >= 0) & (y >= 0) & (x < size - 1) & (y < size - 1)
        i = np.clip(x, 0, size - 2).astype(np.int32)
        j = np.clip(y, 0, size - 2).astype(np.int32)
        u, v = x - i.astype(np.float32), y - j.astype(np.float32)
        cell = i + j * size
        low = (z >= distance[cell]) * (1 - u) + (z >= distance[cell + 1]) * u
        high = (z >= distance[cell + size]) * (1 - u) + (z >= distance[cell + size + 1]) * u
        intensity = np.where(inside, low * (1 - v) + high * v, 1)
        weight = np.exp(-t * optical_depth)
        sunlit += weight * intensity
        total += weight
    return sunlit / total


def sun_scatter(
    canvas: Floats,
    frame: Frame,
    pixels: Indices,
    fog: Fog,
    sun: Floats,
    sun_rgb: Floats,
    shadow: ShadowMap | None,
) -> None:
    """只积分首个表面之前的定向散射，保留光束在几何边缘产生的明暗分界。"""
    if not fog.density or not np.any(sun_rgb) or not len(pixels):
        return
    rays = frame.rays(pixels)
    norm = np.linalg.norm(rays, axis=1)
    direction = rays / norm[:, None]
    inverse = frame.depth[pixels]
    horizon = 12 / (0.12 + np.maximum(0, direction[:, 1]))
    length = np.divide(norm, inverse, where=inverse > 0, out=horizon)
    segment = direction * length[:, None]
    trans = transmission(fog, frame.eye, frame.eye + segment)[:, 0]
    weight = 1 - trans
    if shadow is not None:
        # 对极长的视线，透射低于约千分之一后的部分不再需要投射阴影。
        optical = -np.log(np.maximum(trans, 1e-12))
        segment *= np.minimum(1, 7 / np.maximum(optical, 1e-6))[:, None]
        weight *= _sun_visibility(shadow, frame.eye, segment, np.minimum(optical, 7))
    mu = np.clip(direction @ sun, -1, 1)
    # Henyey-Greenstein 相函数，主光从观察方向射来时光束最亮。
    g = 0.64
    phase = (1 - g * g) / (1 + g * g - 2 * g * mu) ** 1.5
    tint = linear(fog.color) ** 0.8 * sun_rgb
    canvas[pixels] += (weight * (0.05 + phase * 0.10))[:, None] * tint


def contact(frame: Frame, pixels: Indices, n: Floats) -> Floats:
    """屏幕空间短程环境遮蔽。根据接收面法线排除同平面邻点，避免人为压暗整块墙面。"""
    x = pixels % frame.width
    y = pixels // frame.width
    normals = n @ frame.axes
    nx, ny, nz = normals.T
    slope = (
        nz
        + (
            nx * (x.astype(np.float32) + 0.5 - 0.5 * frame.width)
            + ny * (0.5 * frame.height - 0.5 - y.astype(np.float32))
        )
        / frame.focal
    )
    factor = frame.focal / frame.depth[pixels]
    step = max(1, round(frame.height * 0.007))
    radius2 = (step * 6) ** 2
    obstruction = np.zeros(len(pixels), np.float32)
    for ox, oy in ((1, 0), (0, 1), (-1, 0), (0, -1), (2, 2), (-2, 2), (2, -2), (-2, -2)):
        dx, dy = ox * step, oy * step
        address = np.clip(pixels + dx + dy * frame.width, 0, len(frame.depth) - 1)
        sample = frame.depth[address]
        good = (
            (sample > 0)
            & (x + dx >= 0)
            & (x + dx < frame.width)
            & (y + dy >= 0)
            & (y + dy < frame.height)
        )
        # 归一到邻点的像素足迹。仅考虑位于法线正半球内且世界距离相近的邻点。
        delta = np.where(good, frame.focal - np.maximum(sample, 0) * factor, 0)
        distance2 = dx * dx + dy * dy + delta * delta
        cosine = (nx * dx - ny * dy + delta * slope) / np.sqrt(distance2)
        obstruction += good * np.clip(cosine - 0.025, 0, 1) * (radius2 / (radius2 + distance2))
    return np.clip(1 - obstruction[:, None] * 0.157, 0.35, 1).astype(np.float32)


def _primitive(t: Floats, k: Floats) -> Floats:
    # 球内沿弦的 (1 - 距离²/半径²)³ 权重的原函数，t 为归一化弦坐标。
    q = t * t
    return t * (k * k * k - q * (k * k - q * (0.6 * k - q * (1.0 / 7))))


def scatter(
    canvas: Floats, frame: Frame, pixels: Indices, fog: Fog, lights: list[PointLight]
) -> None:
    """积分从相机到首个不透明面之间的光照雾段，视线之外和物体背后的光域不叠加。"""
    rays = frame.rays(pixels)
    length = np.linalg.norm(rays, axis=1)
    direction = np.divide(rays, length[:, None], dtype=np.float32)
    inv = frame.depth[pixels]
    stop = np.divide(length, inv, where=inv > 0, out=np.full_like(inv, np.inf))
    for light in lights:
        if not light.intensity:
            continue
        source = np.asarray(light.position, np.float32) - frame.eye
        radius = light.radius
        projected = direction @ source
        # 最近点到光源距离的平方给出半弦长，先剔除不相交的像素。
        side2 = np.maximum(0, np.dot(source, source) - projected**2)
        near = np.flatnonzero(
            (side2 < radius * radius) & (projected + radius > 0) & (projected - radius < stop)
        )
        if not len(near):
            continue
        center = projected[near]
        k = np.clip(1 - side2[near] / (radius * radius), 0, 1).astype(np.float32)
        half = np.sqrt(k)
        lo = np.maximum(-half, -center / radius).astype(np.float32)
        hi = np.minimum(half, (stop[near] - center) / radius).astype(np.float32)
        span = np.maximum(0, _primitive(hi, k) - _primitive(lo, k)) * radius
        midpoint = center + (lo + hi) * (radius * 0.5)
        world = (frame.eye + direction[near] * midpoint[:, None]).astype(np.float32, copy=False)
        density = fog.density * np.exp(-fog.falloff * np.maximum(world[:, 1] - fog.height, 0))
        energy = (-np.expm1(-density * span)) * (0.18 * light.intensity) / (1 + 8 * (1 - k))
        amount = transmission(fog, frame.eye, world) * energy[:, None]
        canvas[pixels[near]] += amount * linear(light.color)
