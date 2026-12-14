"""基于实际镜像视锥和世界空间水波的菲涅耳反射。"""

import numpy as np
from PIL import Image

from toolkits.studio_chat.scene_effect_light import apply_fog, linear
from toolkits.studio_chat.scene_effects import PointLight, SceneEffects, Water
from toolkits.studio_chat.scene_geometry import Floats, Indices, Scene, unit
from toolkits.studio_chat.scene_raster import Frame, ShadowMap


def filter_reflection(mirror: Floats, wave: float) -> None:
    """对镜面辐射做各向异性预滤波，让未解析的小波纹仍能反射细长光源。"""
    if not wave:
        return
    h, w = mirror.shape[:2]
    # 风浪增大时拉宽竖向高光，平静镜面沿用原始像素。浮点采样保留高亮色。
    # 低分辨率下，缩小和放大的两个双线性核已覆盖数个像素。带宽不足时
    # 逐渐收窄附加散射，防止远处暗水面被相邻发光倒影染亮。
    bandwidth = min(h, 1200) * 0.026
    wave *= min(1.0, bandwidth / 6.0) ** 2
    extent = 1 + bandwidth * wave
    shape = max(1, round(w / (1 + wave))), max(1, round(h / extent))
    for channel in range(3):
        plane = mirror[:, :, channel]
        with (
            Image.fromarray(plane) as source,
            source.resize(shape, Image.Resampling.BILINEAR) as blurred,
            blurred.resize((w, h), Image.Resampling.BILINEAR) as full,
        ):
            plane += (np.asarray(full) - plane) * (0.49 * np.sqrt(wave))


def _normal(water: Water, world: Floats, footprint: Floats, time: float, view: Floats) -> Floats:
    # 水面斜率来自不同频率与传播方向的行波，按透视足迹过滤远处的细小波纹。
    normal = np.zeros_like(world)
    normal[:, 1] = 1
    if not water.wave:
        return normal
    x, z = world[:, 0], world[:, 2]
    # 两组慢变行波输运短波，固定世界坐标。在近景打散规则的相干波峰，远景不引入时间噪声。
    group = np.sin(0.73 * x + 0.93 * z - 3.40 * time, dtype=np.float32)
    swell = np.cos(0.46 * x - 0.64 * z - 2.78 * time, dtype=np.float32)
    x = np.add(x, water.wave * (0.106 * group + 0.064 * swell), dtype=np.float32)
    z = np.add(z, water.wave * (0.091 * group - 0.083 * swell), dtype=np.float32)
    envelope = 1 + (group + swell) * 0.23
    # 短波在长波上压缩和舒展，沿世界空间传播。对解析梯度作低通，远景不产生离散亮点。
    chop = water.wave / (1 + 16 * footprint**2)
    x += chop * 0.028 * np.sin(7.1 * z - 2.2 * x + 5.5 * time)
    z += chop * 0.042 * np.cos(4.2 * x + 5.4 * z - 6.1 * time)
    angle_cos = np.maximum(np.abs(view[:, 1]), 0.035)
    size = footprint * np.sqrt(angle_cos)
    for angle, k, amplitude in (
        (1.37, 1.9, 0.018),
        (0.5, 3.7, 0.014),
        (1.81, 6.8, 0.026),
        (1.14, 10.1, 0.023),
        (2.08, 16.9, 0.019),
        (1.59, 34.3, 0.014),
        (2.62, 47.7, 0.013),
        (0.87, 65.5, 0.012),
        (1.98, 83.6, 0.014),
        (1.33, 121.2, 0.022),
    ):
        dx, dz = float(np.cos(angle)), float(np.sin(angle))
        phase = k * (x * dx + z * dz) - float(np.sqrt(9.81 * k + 0.000073 * k**3)) * time
        # 用水平方向与视线的夹角计算各向异性像素足迹。远处的横向细纹仍可见，
        # 沿视线纵深方向的高频则被逐渐滤除，避免移动时出现摩尔纹。
        slope2 = ((view[:, 0] * dx + view[:, 2] * dz) / angle_cos) ** 2
        width2 = (size * (k * 0.30)) ** 2 * (1 + slope2)
        slope = np.cos(phase) * (amplitude * water.wave) * envelope / (1 + width2)
        normal[:, 0] -= dx * slope
        normal[:, 2] -= dz * slope
    return unit(normal)


def _glints(
    rgb: Floats,
    world: Floats,
    normal: Floats,
    view: Floats,
    water: Water,
    lights: list[PointLight],
    base: Floats,
) -> None:
    """在点光照射的水面区间内求微表面高光。掠射角拉出随波纹移动的彩色光带。"""
    rough = 0.052 + 0.11 * water.wave
    a2 = rough * rough
    # Smith 遮蔽项在余弦接近零时保持有限，避免低角度高光溢出。
    for light in lights:
        if not light.intensity or abs(light.position[1] - water.level) >= light.radius:
            continue
        delta = np.array(light.position, np.float32) - world
        ratio = np.einsum("ij,ij->i", delta, delta) / (light.radius * light.radius)
        ids = np.flatnonzero(ratio < 1)
        if not len(ids):
            continue
        source = unit(delta[ids])
        outgoing = view[ids]
        n = normal[ids]
        halfway = unit(source + outgoing)
        nl = np.clip(np.einsum("ij,ij->i", n, source), 0, 1)
        nv = np.clip(np.einsum("ij,ij->i", n, outgoing), 0, 1)
        nh = np.clip(np.einsum("ij,ij->i", n, halfway), 0, 1)
        vh = np.clip(np.einsum("ij,ij->i", outgoing, halfway), 0, 1)
        fresnel = 0.02 + 0.98 * (1 - vh) ** 5
        distribution = a2 / (np.pi * (1 - (1 - a2) * nh * nh) ** 2)
        masking = (nl + np.sqrt(a2 + (1 - a2) * nl**2)) * (nv + np.sqrt(a2 + (1 - a2) * nv**2))
        spec = distribution * fresnel / masking
        attenuation = light.intensity * (1 - ratio[ids]) ** 2 / (1 + 7 * ratio[ids])
        returned = water.reflectivity * spec / (1 + spec * 0.15)
        rgb[ids] += linear(light.color) * (nl * attenuation)[:, None] * (base + returned[:, None])


def _sample(image: Floats, x: Floats, y: Floats) -> Floats:
    h, w = image.shape[:2]
    x, y = np.clip(x, 0, w - 1), np.clip(y, 0, h - 1)
    x0, y0 = x.astype(np.int32), y.astype(np.int32)
    fx, fy = (x - x0.astype(np.float32))[:, None], (y - y0.astype(np.float32))[:, None]
    x1, y1 = np.minimum(x0 + 1, w - 1), np.minimum(y0 + 1, h - 1)
    a = image[y0, x0] * (1 - fx) + image[y0, x1] * fx
    b = image[y1, x0] * (1 - fx) + image[y1, x1] * fx
    return a * (1 - fy) + b * fy


def shade_water(
    scene: Scene,
    frame: Frame,
    pixels: Indices,
    effects: SceneEffects,
    water: Water,
    mirror: Floats | None,
    sun: Floats,
    shadow: ShadowMap | None,
) -> Floats:
    """按水面的真实深度重建交点，再以局部扰动法线寻找反射相机中的对应点。"""
    depth = np.reciprocal(frame.depth[pixels])
    rays = frame.rays(pixels)
    world = frame.eye + rays * depth[:, None]
    view = -unit(rays)
    footprint = (depth / frame.focal) / np.sqrt(np.maximum(abs(view[:, 1]), 0.04))
    n = _normal(water, world, footprint.astype(np.float32, copy=False), scene.time, view)
    if frame.eye[1] < water.level:
        n = -n
    nv = np.clip(np.einsum("ij,ij->i", n, view), 0, 1)[:, None]
    # 水介质法向反射率约 2%，掠射时逐渐增强。
    fresnel = 0.02 + 0.98 * (1 - nv) ** 5
    # 未解析的微小倾斜面也能把环境亮部送入镜头。平静镜面维持原始能量。
    scatter_floor = 0.12 + water.wave * 0.16
    strength = water.reflectivity * (scatter_floor + (1 - scatter_floor) * fresnel)
    base = linear(water.color)
    nl = np.maximum(n @ sun, 0)[:, None]
    if shadow is not None and sun[1] > 0:
        receiver = np.zeros_like(n)
        receiver[:, 1] = 1
        lit = shadow.visibility(world, receiver)
        # 水面常延伸到阴影图范围外，越界片元不能重复采到边缘的投影。
        uv = (world @ shadow.axes)[:, :2] * shadow.scale + shadow.shift
        inside = np.all((uv >= 1) & (uv < len(shadow.depth) - 1), axis=1)
        nl[inside] *= lit[inside, None]
    color = base * (0.34 + scene.ambient + 0.35 * nl * scene.light.intensity)
    if scene.light.intensity > 0:
        half = unit(view + sun)
        nh = np.clip(np.einsum("ij,ij->i", n, half), 0, 1)[:, None]
        color += (
            fresnel
            * nl
            * (nh ** (600 / (1 + water.wave)))
            * linear(scene.light.color)
            * scene.light.intensity
            * 6
        )
    if effects.pointLights:
        _glints(color, world, n, view, water, effects.pointLights, base)
    if effects.fog is not None:
        color = apply_fog(color, effects.fog, frame.eye, world)
    if mirror is not None:
        # 用镜像相机投影反射方向，按视角压缩扰动，避免近物反射在边缘过度拉伸。
        reflected = 2 * nv * n - view
        reflected[:, 1] *= -1
        ray = reflected @ frame.axes
        px = (pixels % frame.width).astype(np.float32) + 0.5
        py = (pixels // frame.width).astype(np.float32) + 0.5
        focal = frame.focal / np.maximum(ray[:, 2], 0.05)
        # 对掠射和远处水面限制折返采样，防止相邻高光被分割成不连续的小块。
        offset = (0.48 + 0.2 * water.wave) / (1 + footprint * 0.35)
        x = px + offset * (frame.width * 0.5 + focal * ray[:, 0] - px)
        y = py + offset * (frame.height * 0.5 - focal * ray[:, 1] - py)
        # 限制采样越过镜像边缘时的拉丝，渐隐到同一水面的未扰动坐标。
        fade = np.clip(
            np.minimum.reduce([px, frame.width - px, py, frame.height - py])
            / np.maximum(1, np.maximum(abs(x - px), abs(y - py))),
            0,
            1,
        )
        x = px + (x - px) * fade
        y = py + (y - py) * fade
        sampled = _sample(
            mirror,
            (x * (mirror.shape[1] / frame.width) - 0.5).astype(np.float32),
            (y * (mirror.shape[0] / frame.height) - 0.5).astype(np.float32),
        )
        color = color * (1 - strength) + sampled * strength
    return color.astype(np.float32, copy=False)
