"""在可见世界片元上计算有界点光、深度雾、全息表面与多级彩色泛光。"""

import numpy as np
from PIL import Image

from toolkits.studio_chat.scene_effects import Fog, PointLight
from toolkits.studio_chat.scene_geometry import Floats, Geometry, Indices, Scene, _rotation, unit


def linear(color: str) -> Floats:
    """线性 RGB 用于混光和采样，输出 PNG 时统一编码。"""
    return (np.array(list(bytes.fromhex(color[1:])), np.float32) * (1.0 / 255)) ** 2.2


def transmission(fog: Fog, eye: Floats, world: Floats) -> Floats:
    """沿视线积分分层雾密度，跨越地平面的区段分别按均匀介质和指数介质计算。"""
    length = np.linalg.norm(world - eye, axis=1)
    k = fog.falloff
    if k > 1e-20:
        y0 = float(eye[1]) - fog.height
        y1 = world[:, 1] - fog.height
        # 取从高度零面到实际高度的积分，再用两端差除以垂直高度差。
        low = np.minimum(y0, y1)
        high = np.maximum(y0, y1)
        below = np.minimum(high, 0) - np.minimum(low, 0)
        start = np.maximum(low, 0)
        stop = np.maximum(high, 0)
        above = np.exp(-k * start) * (-np.expm1(-k * (stop - start))) / k
        span = high - low
        average = np.divide(below + above, span, out=np.exp(-k * start), where=span > 1e-6)
        length = length * np.clip(average, 0, 1)
    return np.exp(-fog.density * length).astype(np.float32, copy=False)[:, None]


def apply_fog(rgb: Floats, fog: Fog, eye: Floats, world: Floats) -> Floats:
    """单次散射近似，不向被遮挡物体取样。"""
    t = transmission(fog, eye, world)
    return rgb * t + linear(fog.color) * (1 - t)


def add_lights(
    rgb: Floats,
    lights: list[PointLight],
    world: Floats,
    n: Floats,
    view: Floats,
    diffuse: Floats,
    f0: Floats,
    rough: Floats,
) -> None:
    """只为光源半径内的片元计算随距离衰减的漫反射与高光。"""
    for light in lights:
        if not light.intensity:
            continue
        delta = np.asarray(light.position, np.float32) - world
        d2 = np.einsum("ij,ij->i", delta, delta)
        span = light.radius * light.radius
        near = np.flatnonzero(d2 < span)
        if not len(near):
            continue
        ratio = d2[near, None] / span
        attenuation = light.intensity * (1 - ratio) ** 2 / (1 + 7 * ratio)
        direction = unit(delta[near])
        nl = np.clip(np.einsum("ij,ij->i", n[near], direction), 0, 1)[:, None]
        half = unit(view[near] + direction)
        nh = np.clip(np.einsum("ij,ij->i", n[near], half), 0, 1)[:, None]
        power = 2 + 2 / (rough[near] ** 2 + 0.013)
        spec = f0[near] * np.power(nh, power) * (power + 2) / 8
        rgb[near] += attenuation * nl * linear(light.color) * (diffuse[near] + spec)


def hologram_table(scene: Scene, geometry: Geometry) -> Floats | None:
    """将材质引用映射到实例。坐标系跟随刚体旋转与平移，密度按实例大小归一。"""
    if not scene.effects or not scene.effects.hologram:
        return None
    selected = set(scene.effects.hologram)
    table = np.zeros((len(scene.objects), 13), np.float32)
    starts = np.searchsorted(geometry.owner, np.arange(len(scene.objects) + 1))
    for idx, obj in enumerate(scene.objects):
        if obj.material in selected:
            points = geometry.triangles[starts[idx] : starts[idx + 1]].reshape(-1, 3)
            table[idx, :3] = obj.position
            transform = _rotation(obj.rotation)
            table[idx, 3] = 1 / max(float(np.ptp(points @ transform, axis=0).max()), 1e-5)
            table[idx, 4:] = transform.ravel()
    return table


def add_hologram(
    rgb: Floats,
    table: Floats,
    owner: Indices,
    world: Floats,
    n: Floats,
    nv: Floats,
    albedo: Floats,
    emission: Floats,
    time: float,
    scale: Floats,
    bind_n: Floats,
) -> None:
    """全息点阵与低频扫描波叠加到自发光材质，掠射角处突出轮廓。"""
    take = np.flatnonzero(table[owner, 3] > 0)
    if not len(take):
        return
    local = table[owner[take]]
    matrix = local[:, 4:].reshape(-1, 3, 3)
    xyz = np.einsum("ij,ijk->ik", world[take] - local[:, :3], matrix) * local[:, 3:4]
    # 在法线的主方向上选择投影面，避免顶面退化为一根线。
    axis = abs(np.einsum("ij,ijk->ik", bind_n[take], matrix)).argmax(axis=1)
    u = xyz[np.arange(len(take)), np.where(axis == 0, 2, 0)]
    v = xyz[np.arange(len(take)), np.where(axis == 1, 2, 1)]
    # 高频图案按投影间距逐步衰减，减少摄像机移动时的摩尔纹。
    contrast = np.clip((scale[take] / (84 * local[:, 3]) - 1.3) / 2, 0, 1)
    x, y = u * 84, v * 84
    # 固定物面格点的亮度和疏密，运动过程中不重新采样随机数。
    code = np.floor(x).astype(np.int64) * 7919 + np.floor(y).astype(np.int64) * 104729
    code = (code ^ (code >> 16)) * 0x45D9F3B
    seed = (((code ^ (code >> 16)) * 2654435761) & 65535).astype(np.float32) / 65536
    cell = (x % 1 - 0.5) ** 2 + (y % 1 - 0.5) ** 2
    spots = np.exp(-cell * 32) * np.maximum(0, seed - 0.25) ** 2 * 3.4
    dots = 0.045 + (spots - 0.045) * contrast
    band = (0.5 + 0.5 * np.cos((xyz[:, 1] * 5 - time * 0.8) * np.pi * 2)) ** 9
    line = 0.5 + 0.5 * np.sin(v * 64 * np.pi * 2 + time * 5) * contrast
    edge = np.clip(1 - nv[take, 0], 0, 1) ** 2.25
    # 单独压缩均匀自发光，为受光面、接缝和掠射高光保留动态范围。
    pigment = albedo[take]
    power = emission[take]
    reflected = np.maximum(rgb[take] - pigment * power, 0)
    reflected *= 0.36 / (1 + reflected.max(axis=1, keepdims=True))
    strength = 0.58 + 0.64 * power / (1 + power)
    sky = np.clip(0.5 + 0.5 * n[take, 1], 0, 1)
    body = (0.014 + 0.19 * sky**2 + 0.035 * line + 0.034 * band)[:, None]
    # 薄膜偏色由法线方向和扫描波调制，色彩以材质本身为基准。
    cold = pigment * np.array([0.44, 0.57, 1.0], np.float32)
    warm = np.clip(n[take, 0] * 0.86 + 0.14 * band, 0, 1)[:, None] ** 4
    rim = pigment * (1 - warm) + warm * np.array([1.0, 0.51, 0.21], np.float32)
    energy = body * cold + rim * (edge * 1.45)[:, None] + dots[:, None] * (1.48 * pigment + 0.24)
    rgb[take] = reflected + strength * energy + (edge**2 * 0.25)[:, None]


def add_bloom(hdr: Floats, strength: float) -> None:
    """从线性高动态范围提取亮源，在多个半径进行保色散射后再压缩亮部。"""
    h, w = hdr.shape[:2]
    peak = np.max(hdr, axis=2)
    if not strength or not np.any(peak > 0.68):
        return
    # 使用有界的亮度映射，只压缩辉光能量，源片元仍保留原始动态范围。
    gain = np.clip((peak - 0.68) / np.maximum(peak, 0.68), 0, 1)
    # 分通道浮点金字塔保留接近黑色的弱光，避免八位模糊在暗背景产生色块。
    base = max(2, round(min(h, w) / 120))
    gain /= 1 + peak
    for channel in range(3):
        with Image.fromarray((hdr[:, :, channel] * gain).astype(np.float32)) as image:
            for scale, weight in ((base, 0.76), (base * 3, 0.94), (base * 9, 1.08)):
                shape = (max(1, w // scale), max(1, h // scale))
                with (
                    image.resize(shape, Image.Resampling.BILINEAR) as small,
                    small.resize((w, h), Image.Resampling.BICUBIC) as full,
                ):
                    hdr[:, :, channel] += np.maximum(np.asarray(full), 0) * (strength * weight)
