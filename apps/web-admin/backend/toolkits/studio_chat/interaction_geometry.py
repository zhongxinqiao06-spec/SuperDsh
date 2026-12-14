"""从已验证的场景构建漫游网格。浏览器只读取顶点、索引与固定的场景参数。"""

from base64 import b64encode

import numpy as np

from toolkits.studio_chat.scene_geometry import (
    Geometry,
    Scene,
    _rotation,
    deform_geometry,
    effective_motions,
    prepare_rest,
)
from toolkits.studio_chat.scene_material_space import band_extents, material_frames, pattern_frames


def _vertices(scene: Scene, geometry: Geometry) -> tuple[str, str]:
    """局部平面投影为每个面保留材质坐标，硬边、法线和 UV 接缝不共享顶点。"""
    triangles, normals, owner = geometry.triangles, geometry.normals, geometry.owner
    origins = np.asarray([obj.position for obj in scene.objects], np.float32)
    scales = np.asarray([obj.scale for obj in scene.objects], np.float32)
    rotations = np.asarray([_rotation(obj.rotation) for obj in scene.objects], np.float32)
    frames = material_frames(scene, geometry)
    bands = band_extents(scene, geometry, frames)
    patterns = pattern_frames(scene, geometry, frames)
    for anchor, (origin, scale) in patterns.items():
        origins[anchor], scales[anchor] = origin, scale
    frame = frames[owner]
    local = ((triangles - origins[frame, None]) @ rotations[frame]) / scales[frame, None]
    directions = (normals @ rotations[frame]).mean(axis=1)
    axis = np.argmax(abs(directions), axis=1)
    sign = np.sign(directions[np.arange(len(axis)), axis])[:, None]
    u = np.where(axis[:, None] == 0, -local[:, :, 2], local[:, :, 0]) * sign + 0.5
    v = np.where(axis[:, None] == 1, -local[:, :, 2], local[:, :, 1]) + 0.5
    # 渐变和径向分瓣分别用静止姿态下的归一高度和截面坐标，不能沿用楼面网格 UV。
    materials = {m.id: m.surface for m in scene.materials}
    starts = np.searchsorted(owner, np.arange(len(scene.objects) + 1))
    for index, item in enumerate(scene.objects):
        surface = materials[item.material]
        if not surface:
            continue
        span = slice(starts[index], starts[index + 1])
        if surface.kind == "stripes" and int(frames[index]) in patterns:
            # 弧面顶部法线转向 Y 时也按静止局部高度连续插值，不切换到 Z 平面。
            v[span] = local[span, :, 1] + 0.5
        elif surface.kind == "radial":
            u[span], v[span] = local[span, :, 0], local[span, :, 2]
        elif surface.kind == "band":
            # 保留连续高度，逐像素检验边界，避免粗三角面的两端同在带外时丢失窄带。
            low, high = bands[int(frames[index])]
            v[span] = (local[span, :, 1] - low) / (high - low) if high - low > 1e-6 else 0.5
        elif surface.kind == "gradient":
            y = local[span, :, 1]
            anchor = frames[index]
            reference = local[starts[anchor] : starts[anchor + 1], :, 1]
            height = float(np.ptp(reference))
            side = 0.5 - 0.5 * (normals[span] @ rotations[anchor, :, 1])
            ratio = np.clip((reference.max() - y) / height, 0.0, 1.0) if height > 1e-6 else side
            v[span] = ratio + 0.72 * ratio * (1 - ratio) * (side - ratio)
    objects = np.broadcast_to(owner[:, None], u.shape)
    attributes = np.stack((u, v, objects), axis=2)
    data = np.concatenate((triangles, normals, attributes), axis=2).astype("<f4")
    if not np.isfinite(data).all():
        raise ValueError("漫游场景含无效坐标")
    # 逆索引恢复原始面序及其所属实例，所有二进制数组都按小端编码。
    points, faces = np.unique(data.reshape(-1, 9), axis=0, return_inverse=True)
    vertices = b64encode(points.astype("<f4", copy=False).tobytes()).decode("ascii")
    indices = b64encode(faces.astype("<u4").tobytes()).decode("ascii")
    return vertices, indices


def compile_scene(spec: dict[str, object], size: tuple[int, int] | None) -> dict[str, object]:
    """由同一份源稿生成可重新核对的漫游数据，不接受外部二进制网格或脚本。"""
    if not isinstance(spec, dict):
        raise ValueError("漫游需要三维工程对象")
    scene, geometry = prepare_rest(spec)
    if scene.motions:
        deform_geometry(scene, geometry, scene.time)
    if size != (scene.width, scene.height):
        raise ValueError("漫游场景和机位画幅不一致")
    for material in scene.materials:
        label = material.surface.text if material.surface else None
        if label and (not label.isprintable() or "<" in label or ">" in label):
            raise ValueError("漫游材质只接受纯文字标签")
    vertices, indices = _vertices(scene, geometry)
    # 与离线渲染使用相同的四维随机序列，粒子在切换机位时不会换位或改变半径。
    seeds = []
    for field in scene.effects.particles if scene.effects else []:
        samples = np.random.default_rng(field.seed).random((field.count, 4))
        seeds.append(b64encode(samples.astype("<f4").tobytes()).decode("ascii"))
    return {
        "source": scene.model_dump(mode="json"),
        "vertices": vertices,
        "indices": indices,
        "triangles": len(geometry.triangles),
        "motions": effective_motions(scene, geometry),
        "particleSamples": seeds,
    }
