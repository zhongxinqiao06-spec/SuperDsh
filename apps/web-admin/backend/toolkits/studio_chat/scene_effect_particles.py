"""在场景空间投射粒子。深度与镜面裁切和实体网格保持一致。"""

import numpy as np

from toolkits.studio_chat.scene_effect_light import linear, transmission
from toolkits.studio_chat.scene_effects import ParticleField
from toolkits.studio_chat.scene_geometry import Floats, Scene
from toolkits.studio_chat.scene_raster import Frame
from toolkits.studio_chat.scene_transparency import ParticleBatch

_MAX_FRAGMENTS = 2_097_152


def _curve(field: ParticleField, time: float, samples: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """归一化三维轨迹与亮度包络，近远段分离，弧带端部渐隐后再循环。"""
    size = np.asarray(field.size)
    speed = max(field.velocity, key=abs)
    ribbon = field.kind == "ribbon"
    length = np.hypot(size[0], size[1]) * (1 if ribbon else 2.2)
    cycle = speed * time / max(length, 1e-6)
    u = (samples[:, 0] + cycle * (0.9 + 0.2 * samples[:, 3])) % 1
    phase = 2 * np.pi * u
    a, b = 2 * samples[:, 1] - 1, 2 * samples[:, 2] - 1
    spread = 0.04 + 0.07 * b**2
    fade = (0.97 - 0.28 * b**2) * (0.85 + 0.15 * np.cos(phase * 3 + 5 * a))
    if ribbon:
        x = 0.97 * (u - 0.5)
        y = 0.62 * (2 * u - 1) ** 2 - 0.28 + spread * a + 0.036 * np.sin(phase * 2)
        z = 0.28 * np.sin(phase - 0.65) + 0.15 * b
        fade *= np.minimum(1, 3 * np.sin(np.pi * u)) ** 2
    else:
        radius = 0.366 + 0.028 * np.sin(3 * phase + 0.4) + 0.75 * spread * a
        x = radius * np.cos(phase)
        y = radius * np.sin(phase) + 0.02 * np.sin(2 * phase)
        z = 0.24 * np.sin(phase + 0.7) + 0.09 * np.cos(2 * phase) + 0.13 * b
    return np.stack((x, y, z), axis=1) * size, fade.astype(np.float32)


def _positions(field: ParticleField, time: float) -> tuple[Floats, Floats, Floats | None]:
    # 每次从种子和绝对时间计算，视频跳帧和回放不依赖上次请求状态。
    samples = np.random.default_rng(field.seed).random((field.count, 4))
    size = np.asarray(field.size)
    opacity = None
    if field.kind == "mist":
        drift = np.remainder(np.asarray(field.velocity) * time, size)
        offsets = np.remainder(samples[:, :3] * size + drift, size) - 0.5 * size
    else:
        offsets, opacity = _curve(field, time, samples)
    centers = (np.asarray(field.center) + offsets).astype(np.float32)
    radii = (field.radius * (0.52 + 0.78 * samples[:, 3])).astype(np.float32)
    return centers, radii, opacity


def add_particles(
    image: Floats,
    scene: Scene,
    frame: Frame,
    *,
    mirror: bool,
    pending: list[ParticleBatch] | None = None,
) -> None:
    """叠加具有世界半径和柔和边缘的发光粒子，每个采样点单独做深度比较。"""
    effects = scene.effects
    if effects is None:
        return
    remaining = _MAX_FRAGMENTS
    canvas = image.reshape(-1, 3)
    for field in effects.particles:
        if not field.intensity:
            continue
        world, radii, opacity = _positions(field, scene.time)
        camera = (world - frame.eye) @ frame.axes
        front = camera[:, 2] >= 0.015
        if mirror and effects.water:
            level = effects.water.level
            front &= (world[:, 1] - level) * (scene.camera.eye[1] - level) > 0
        if not np.any(front):
            continue
        p = camera[front]
        scale = frame.focal / p[:, 2]
        x = frame.width * 0.5 + p[:, 0] * scale
        y = frame.height * 0.5 - p[:, 1] * scale
        exact = radii[front] * scale
        radius = np.maximum(exact, 0.84)
        x0 = np.clip(np.floor(x - radius), 0, frame.width).astype(np.int32)
        y0 = np.clip(np.floor(y - radius), 0, frame.height).astype(np.int32)
        dx = np.clip(np.ceil(x + radius), 0, frame.width).astype(np.int32) - x0
        dy = np.clip(np.ceil(y + radius), 0, frame.height).astype(np.int32) - y0
        spans = dx * dy
        ends = np.cumsum(spans, dtype=np.int64)
        total = int(ends[-1])
        remaining -= total
        if remaining < 0:
            raise ValueError("粒子投影面积超限，请减小粒子半径、数量或采样")
        start = ends.astype(np.int32) - spans
        energy = linear(field.color) * field.intensity * np.clip(exact[:, None] / 0.75, 0.08, 1)
        if opacity is not None:
            energy *= opacity[front, None]
        if effects.fog:
            energy *= transmission(effects.fog, frame.eye, world[front])
        for lo in range(0, total, 65536):
            seq = np.arange(lo, min(lo + 65536, total), dtype=np.int32)
            index = np.searchsorted(ends, seq, side="right")
            offset = seq - start[index]
            px = x0[index] + offset % dx[index]
            py = y0[index] + offset // dx[index]
            target = py * frame.width + px
            dist = (
                (px.astype(np.float32) + 0.5 - x[index]) ** 2
                + (py.astype(np.float32) + 0.5 - y[index]) ** 2
            ) / radius[index] ** 2
            visible = (dist < 1) & (1 / p[index, 2] > frame.depth[target])
            amount = (1 - dist[visible, None]) ** 2
            radiance = energy[index[visible]] * amount
            if pending is None:
                np.add.at(canvas, target[visible], radiance)
            elif len(radiance):
                pending.append(
                    ParticleBatch(
                        target[visible].astype(np.int32), 1 / p[index[visible], 2], radiance
                    )
                )
