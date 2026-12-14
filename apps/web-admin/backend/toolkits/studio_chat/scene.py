"""服务器 CPU 三维场景。输入仅为受限数值和颜色，输出为 PNG 或可核对的相机可见性。"""

from hashlib import sha256
from io import BytesIO

import numpy as np
from PIL import Image

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_effect_light import (
    add_bloom,
    add_hologram,
    add_lights,
    apply_fog,
    hologram_table,
)
from toolkits.studio_chat.scene_effect_particles import add_particles
from toolkits.studio_chat.scene_effect_volume import atmosphere, contact, scatter, sun_scatter
from toolkits.studio_chat.scene_effect_water import filter_reflection, shade_water
from toolkits.studio_chat.scene_geometry import Floats, Indices, Scene, prepare, prepare_rest, unit
from toolkits.studio_chat.scene_motion import deform_geometry
from toolkits.studio_chat.scene_occlusion import frame_occlusion
from toolkits.studio_chat.scene_raster import (
    Frame,
    ShadowMap,
    fragment_data,
    project,
    soften_contours,
)
from toolkits.studio_chat.scene_transparency import ParticleBatch, opacity_table, stacks
from toolkits.studio_chat.surfaces import SurfaceTable, prepare_surfaces, shade_surfaces


def validate_scene(spec: dict[str, object]) -> dict[str, object]:
    """校验完整的资源引用、三角面和实例预算，返回可 JSON 序列化且可重绘的独立副本。"""
    scene, _ = prepare(spec)
    return scene.model_dump(mode="json")


def _color(value: str) -> Floats:
    return np.array(list(bytes.fromhex(value[1:])), np.float32) * (1.0 / 255)


def _material_table(scene: Scene) -> Floats:
    materials = {mat.id: mat for mat in scene.materials}
    table = np.empty((len(scene.objects), 7), np.float32)
    for idx, item in enumerate(scene.objects):
        material = materials[item.material]
        table[idx, :3] = _color(material.color) ** 2.2
        table[idx, 3:] = material.roughness, material.metallic, material.emission, material.gain
    return table


def _dot(a: Floats, b: Floats) -> Floats:
    return np.einsum("ij,ij->i", a, b)[:, None]


def _shade(
    scene: Scene,
    frame: Frame,
    pixels: Indices,
    table: Floats,
    sun: Floats,
    shadow: ShadowMap | None,
    surfaces: SurfaceTable,
    holograms: Floats | None,
    layer: tuple[Indices, Floats] | None = None,
    *,
    defer_tone: bool = False,
) -> Floats:
    world, n, owner, bind, bind_n = fragment_data(frame, pixels, layer)
    inv = frame.depth[pixels] if layer is None else layer[1]
    view = unit(frame.eye - world)
    # 支持双面薄片，法线朝向当前观看侧。粗糙度影响高光形状及环境反射清晰度。
    nv = _dot(n, view)
    n[nv[:, 0] < 0] *= -1
    if bind_n is not n:
        bind_n[nv[:, 0] < 0] *= -1
    nv = abs(nv)
    mat = table[owner]
    albedo, rough, metal, emission = mat[:, :3], mat[:, 3:4], mat[:, 4:5], mat[:, 5:6]
    receiver = n
    if surfaces:
        relief = np.zeros_like(n)
        albedo, emission = shade_surfaces(
            surfaces,
            bind,
            bind_n,
            owner,
            albedo,
            emission,
            footprint=np.reciprocal(inv * frame.focal),
            view=view,
            relief=relief,
        )
        if np.any(relief):
            n = unit(n + relief)
            nv = np.clip(_dot(n, view), 0, 1)
    nl = np.clip(n @ sun, 0, 1)[:, None]
    half = unit(view + sun)
    nh = np.maximum(_dot(n, half), 0)
    vh = np.clip(_dot(view, half), 0, 1)
    visible = np.zeros_like(nl)
    if shadow is None:
        visible.fill(1)
    elif np.all(nl > 0):
        visible[:, 0] = shadow.visibility(world, receiver)
    elif np.any(nl > 0):
        # 背光面没有直射分量，避免为其展开九点阴影过滤。
        lit = nl[:, 0] > 0
        visible[lit, 0] = shadow.visibility(world[lit], receiver[lit])
    direct = visible * scene.light.intensity * nl * (_color(scene.light.color) ** 2.2)
    diffuse = albedo * (1 - metal)
    f0 = 0.04 * (1 - metal) + albedo * metal
    fresnel = f0 + (1 - f0) * (1 - vh) ** 5
    # GGX 法线分布与近似几何衰减。最小粗糙度限制孤立高亮样点。
    a2 = np.maximum(rough, 0.16) ** 4
    distribution = a2 / (np.pi * (1 + (a2 - 1) * nh**2) ** 2)
    k = ((rough + 1) ** 2) / 8
    specular = distribution * fresnel / (4 * (nv * (1 - k) + k) * (nl * (1 - k) + k))
    color = direct * (diffuse * (1 - fresnel) + specular)

    # 半球环境光与柔光带只近似天空反射，不将环境项当作场景物件的真实互反射。
    normal_y = n[:, 1:2]
    sky = np.array([0.78, 0.87, 1.0], np.float32)
    color += scene.ambient * diffuse * (0.64 + 0.36 * normal_y) * sky
    reflection = 2 * nv * n - view
    reflected = reflection[:, 1:2]
    ramp = np.clip(0.5 + reflected / (0.14 + 1.7 * rough), 0, 1)
    band = np.exp(-(((reflected - 0.4) / (0.11 + 0.6 * rough)) ** 2))
    # 两侧柔光窗为光滑材质提供纵向轮廓，越粗糙越模糊。
    window_x = (abs(reflection[:, 0:1]) - 0.84) / (0.055 + 0.3 * rough)
    window_y = (reflected - 0.18) / (0.4 + rough)
    window = np.exp(-(window_x**2 + (window_y**2) ** 2)) * np.clip(reflection[:, 2:3] * 3, 0, 1)
    environment = 0.09 + 0.9 * ramp * sky + (1 - rough) * (1.9 * band + 6 * window)
    color += scene.ambient * environment * (f0 + (1 - f0) * (1 - nv) ** 5)
    # 暗面保留粗糙材质的掠射轮廓，近距离接触只压低反射光，不改变自发光。
    color += scene.ambient * (1 - nv) ** 3 * (0.08 + 0.24 * rough) * (0.4 * albedo + 0.6 * sky)
    # 光照一并接受近场遮蔽，点光照亮的室内也保留桌脚、柜体与地面的接触阴影。
    # 自发光独立叠加，避免遮蔽项误暗发光图案。
    if scene.effects is not None and scene.effects.pointLights:
        add_lights(color, scene.effects.pointLights, world, n, view, diffuse, f0, rough)
    if scene.effects is not None and (scene.ambient or scene.effects.pointLights) and layer is None:
        color *= contact(frame, pixels, receiver)
    color += albedo * emission
    if scene.effects is not None:
        if holograms is not None:
            add_hologram(
                color,
                holograms,
                owner,
                bind,
                n,
                nv,
                albedo,
                emission,
                scene.time,
                inv * frame.focal,
                bind_n,
            )
        color *= mat[:, 6:7]
        if scene.effects.fog is not None:
            color = apply_fog(color, scene.effects.fog, frame.eye, world)
        return np.maximum(color, 0).astype(np.float32, copy=False)
    color *= mat[:, 6:7]
    return color if defer_tone or layer is not None else _tone(color)


def _tone(color: Floats, *, preserve_hue: bool = False) -> Floats:
    # 亮部逐渐压缩，给高光留余量。在线性空间合并子像素后才做输出编码。
    if preserve_hue:
        # 同色光源按峰值统一压缩，避免逐通道截断将饱和霓虹洗成白色。
        peak = np.max(color, axis=-1, keepdims=True)
        shoulder = np.maximum(0, peak - 0.53)
        target = 0.53 + 0.47 * shoulder / (0.47 + shoulder)
        return (color * (target / np.maximum(0.53, peak))).astype(np.float32, copy=False)
    bright = np.maximum(0, color - 0.7)
    color = np.minimum(color, 0.7) + 0.3 * bright / (0.3 + bright)
    return np.maximum(color, 0).astype(np.float32, copy=False)


def render_scene(spec: dict[str, object]) -> bytes:
    """按当前机位绘制透视静帧，支持 1 或 4 次子像素采样，不读取外部资源。"""
    return _render(spec, None)[0]


def render_observed(spec: dict[str, object], ids: set[str]) -> tuple[bytes, list[Record]]:
    """同一投影产生审图原片和遮挡证据，测量只允许单样本帧。"""
    return _render(spec, ids)


def _render(spec: dict[str, object], ids: set[str] | None) -> tuple[bytes, list[Record]]:
    scene, rest = prepare_rest(spec)
    if ids is not None and scene.samples != 1:
        raise ValueError("实拍遮挡需要单样本机位")
    geometry = deform_geometry(scene, rest, scene.time)
    binding = rest if scene.motions else None
    opacity = opacity_table(scene)
    frame = project(scene, geometry, rest=binding, opacity=opacity)
    observed = (
        frame_occlusion(frame, [o.id for o in scene.objects], ids, opacity)["objects"]
        if ids is not None
        else []
    )
    sun = unit(np.asarray(scene.light.direction, np.float32))
    shadow = None
    if scene.light.shadows and scene.light.intensity:
        shadow = ShadowMap.create(geometry, sun, min(1024, max(384, scene.width)), opacity)
    table = _material_table(scene)
    surfaces = prepare_surfaces(scene, rest)
    holograms = hologram_table(scene, rest)
    effects = scene.effects
    water = effects.water if effects else None
    sky, ground = _color(scene.background), _color(scene.horizon)

    def draw(view: Frame, mirror: Floats | None = None, *, reflecting: bool = False) -> Floats:
        # 镜像和主画面共用灯光、阴影、几何材质表。HDR 缓冲中只为最终可见样本着色。
        rows = np.arange(view.height, dtype=np.float32)
        blend = rows[:, None] / (view.height - 1)
        if reflecting:
            blend = 1 - blend
        backdrop = (sky * (1 - blend) + ground * blend) ** 2.2
        image = np.broadcast_to(backdrop[:, None], (view.height, view.width, 3)).astype(
            np.float32, order="C"
        )
        if effects and effects.fog:
            atmosphere(
                image,
                view,
                effects.fog,
                sun,
                (_color(scene.light.color) ** 2.2) * scene.light.intensity,
            )
        canvas = image.reshape(-1, 3)
        for start in range(0, len(view.face), 65536):
            faces = view.face[start : start + 65536]
            indices = np.flatnonzero(faces >= 0).astype(np.int32) + start
            if indices.size:
                canvas[indices] = _shade(
                    scene,
                    view,
                    indices,
                    table,
                    sun,
                    shadow,
                    surfaces,
                    holograms,
                    defer_tone=opacity is not None,
                )
            if effects and water and not reflecting:
                wet = np.flatnonzero(faces == -2).astype(np.int32) + start
                if wet.size:
                    canvas[wet] = shade_water(scene, view, wet, effects, water, mirror, sun, shadow)
            if effects and effects.fog and effects.fog.density and effects.pointLights:
                scatter(
                    canvas,
                    view,
                    np.arange(start, start + len(faces), dtype=np.int32),
                    effects.fog,
                    effects.pointLights,
                )
            if effects and effects.fog and effects.fog.density and scene.light.intensity:
                sun_scatter(
                    canvas,
                    view,
                    np.arange(start, start + len(faces), dtype=np.int32),
                    effects.fog,
                    sun,
                    (_color(scene.light.color) ** 2.2) * scene.light.intensity,
                    shadow,
                )
        pending: list[ParticleBatch] | None = [] if opacity is not None else None
        if effects and effects.particles:
            add_particles(image, scene, view, mirror=reflecting, pending=pending)
        if opacity is not None:
            for stack in stacks(view, opacity):
                if pending:
                    stack.attenuate(pending, opacity, view)
                # 不同交点独立插值法线和绑定空间坐标。先合成线性光，再做一次高光滤波与输出编码。
                rgba = np.empty((len(stack.pixels), 3), np.float32)
                for start in range(0, len(stack.pixels), 32768):
                    batch = slice(start, start + 32768)
                    rgba[batch] = _shade(
                        scene,
                        view,
                        stack.pixels[batch],
                        table,
                        sun,
                        shadow,
                        surfaces,
                        holograms,
                        (stack.face[batch], stack.depth[batch]),
                    )
                rgba *= stack.weight[:, None]
                targets = stack.pixels[stack.first]
                canvas[targets] = canvas[targets] * stack.through[:, None] + np.add.reduceat(
                    rgba, stack.first, axis=0
                )
                # 单采样最终轮廓判定使用第一层实际几何，不能把玻璃轮廓当成背景。
                view.face[targets] = stack.face[stack.first]
                view.depth[targets] = stack.depth[stack.first]
        if pending:
            for batch_data in pending:
                np.add.at(canvas, batch_data.pixels, batch_data.radiance)
        if opacity is not None and effects is None:
            for start in range(0, len(view.face), 65536):
                targets = (
                    np.flatnonzero(view.face[start : start + 65536] >= 0).astype(np.int32) + start
                )
                canvas[targets] = _tone(canvas[targets])
        return image

    reflected = None
    if water is not None and water.reflectivity > 0 and np.any(frame.face == -2):
        reflected = draw(
            project(scene, geometry, mirror_y=water.level, rest=binding, opacity=opacity),
            reflecting=True,
        )
        filter_reflection(reflected, water.wave)
    image = draw(frame, reflected)
    del reflected
    factor = 2 if scene.samples == 4 else 1
    if factor > 1:
        image = image.reshape(scene.height, factor, scene.width, factor, 3).mean(axis=(1, 3))
    if effects and effects.bloom:
        add_bloom(image, effects.bloom)
    output = np.empty((scene.height, scene.width, 3), np.uint8)
    for start in range(0, scene.height, 32):
        count = min(scene.height - start, 32)
        slab = image[start : start + count]
        if effects is not None:
            slab = _tone(slab, preserve_hue=True)
        output[start : start + count] = np.rint(np.clip(slab, 0, 1) ** (1 / 2.2) * 255).astype(
            np.uint8
        )
    if scene.samples == 1 and effects is not None:
        soften_contours(frame, output)
    if effects and effects.grade:
        # 固定三通道曲线在所有帧和镜头间复用，避免直方图逐帧变化引起曝光闪烁。
        for channel, knots in enumerate(effects.grade):
            curve = (
                np.interp(np.arange(256), np.linspace(0, 255, 17), knots).round().astype(np.uint8)
            )
            output[:, :, channel] = curve[output[:, :, channel]]
    with Image.fromarray(output) as png, BytesIO() as target:
        png.save(target, "PNG", compress_level=3)
        return target.getvalue(), observed


def scene_report(spec: dict[str, object]) -> dict[str, object]:
    """由真实深度缓冲提取可见面积和屏幕框。即使不可见也给出世界范围，便于检查落地和穿插。"""
    scene, geometry = prepare(spec)
    opacity = opacity_table(scene)
    frame = project(scene, geometry, opacity=opacity)
    total = len(frame.face)
    factor = 2 if scene.samples == 4 else 1
    # 按面归属执行分块归约。即使实例很多，也只需线性扫描一次深度缓冲。
    size = len(scene.objects)
    counts = np.zeros(size, np.float64)
    near = np.zeros(size, np.float32)
    left, top = np.full((2, size), max(scene.width, scene.height), np.int32)
    right, bottom = np.zeros((2, size), np.int32)
    water_pixels = 0.0

    def record(pixels: Indices, faces: Indices, depth: Floats, weight: Floats | None) -> None:
        owners = frame.visible.owner[faces]
        counts[:] += np.bincount(owners, weights=weight, minlength=size)
        x = (pixels % frame.width) // factor
        y = (pixels // frame.width) // factor
        np.minimum.at(left, owners, x)
        np.maximum.at(right, owners, x)
        np.minimum.at(top, owners, y)
        np.maximum.at(bottom, owners, y)
        np.maximum.at(near, owners, depth)

    remaining = None
    if opacity is not None:
        remaining = np.ones(total, np.float32)
        for stack in stacks(frame, opacity):
            remaining[stack.pixels[stack.first]] = stack.through
            take = stack.weight > 0
            record(stack.pixels[take], stack.face[take], stack.depth[take], stack.weight[take])
    for start in range(0, total, 131072):
        faces = frame.face[start : start + 131072]
        if remaining is not None:
            water_pixels += float(
                remaining[start : start + 131072][faces == -2].sum(dtype=np.float64)
            )
            local = np.flatnonzero((faces >= 0) & (remaining[start : start + 131072] > 0))
        else:
            water_pixels += int(np.count_nonzero(faces == -2))
            local = np.flatnonzero(faces >= 0)
        pixels = local.astype(np.int32) + start
        if len(pixels):
            record(
                pixels,
                faces[local],
                frame.depth[pixels],
                remaining[pixels] if remaining is not None else None,
            )
    rows: list[dict[str, object]] = []
    visible: list[str] = []
    # 用未裁切的世界几何，不能让切换机位改变模型的物理范围。
    starts = np.searchsorted(geometry.owner, np.arange(len(scene.objects) + 1))
    for index, item in enumerate(scene.objects):
        points = geometry.triangles[starts[index] : starts[index + 1]].reshape(-1, 3)
        count = float(counts[index])
        bounds, nearest, touches = None, None, False
        if count:
            visible.append(item.id)
            x0, x1, y0, y1 = (
                int(left[index]),
                int(right[index]),
                int(top[index]),
                int(bottom[index]),
            )
            bounds = [x0, y0, x1 - x0 + 1, y1 - y0 + 1]
            touches = x0 == 0 or y0 == 0 or x1 == scene.width - 1 or y1 == scene.height - 1
            nearest = round(float(1 / near[index]), 6)
        rows.append(
            {
                "id": item.id,
                "worldMin": [round(float(x), 6) for x in points.min(axis=0)],
                "worldMax": [round(float(x), 6) for x in points.max(axis=0)],
                "visiblePixels": count / scene.samples,
                "bounds": bounds,
                "coverage": round(count / total, 8),
                "nearestDepth": nearest,
                "touchesFrame": touches,
            }
        )
    return {
        "width": scene.width,
        "height": scene.height,
        "samples": scene.samples,
        "triangles": len(geometry.triangles),
        "geometrySha256": sha256(
            geometry.triangles.astype("<f4", copy=False).tobytes()
        ).hexdigest(),
        "visibleObjects": visible,
        "objects": rows,
        "backgroundFraction": round(
            max(0.0, (total - water_pixels - float(counts.sum())) / total), 8
        ),
        "waterFraction": round(water_pixels / total, 8),
    }
