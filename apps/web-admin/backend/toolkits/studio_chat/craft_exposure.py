"""以实际投影区域统计匹配参考图曝光，不允许把图像作为表面纹理。"""

from copy import deepcopy
from io import BytesIO

import numpy as np
from PIL import Image

from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_geometry import prepare
from toolkits.studio_chat.scene_raster import project


def _tones(values: np.ndarray) -> np.ndarray:
    return np.quantile(values, [0.35, 0.65, 0.85, 0.95], axis=0)


def _rgb(image: bytes) -> np.ndarray:
    with Image.open(BytesIO(image)) as picture:
        return np.asarray(
            picture.convert("RGB").resize((384, 224), Image.Resampling.LANCZOS), float
        )


def match_light(task: CreativeSession, hero: Record, rect: list[float]) -> Record:
    """对比参考局部和实体可见面亮度分布，自适应曝光，保留误差最低的实际渲染。"""
    if not task.reference:
        return hero
    sample = {**hero, "width": 384, "height": 224, "samples": 1}
    scene, geo = prepare(sample)
    mask = (project(scene, geo).face >= 0).reshape(224, 384)
    x0, y0, x1, y1 = [round(v * 0.32) for v in rect]
    patch = _rgb(task.reference)[y0:y1, x0:x1]
    if not patch.size or mask.sum() < 48:
        return hero
    outside = np.vstack((patch[0], patch[-1], patch[:, 0], patch[:, -1]))
    distance = np.linalg.norm(patch - np.median(outside, axis=0), axis=2).ravel()
    count = min(len(distance), int(mask.sum()))
    target = _tones(patch.reshape(-1, 3)[np.argsort(distance)[-count:]])
    best, loss = hero, float("inf")
    steps = []
    current = deepcopy(sample)
    gain = 1.0
    for _ in range(5):
        for m in current["materials"]:
            m["gain"] = gain
        pixels = _rgb(render_scene(current))[mask]
        observed = _tones(pixels)
        error = (
            float(abs(observed - target).mean()) + float((pixels.min(axis=1) > 247).mean()) * 100
        )
        steps.append({"gain": gain, "error": round(error, 3), "tones": observed.round(1).tolist()})
        if error < loss:
            best = {**hero, "materials": deepcopy(current["materials"])}
            loss = error
        ratio = float(np.median((target + 8) / (observed + 8)))
        next_gain = float(np.clip(gain * ratio**2.2, 0.0625, 32))
        if abs(next_gain - gain) < 0.02 * gain:
            break
        gain = round(next_gain, 5)
    task.save(
        "exposure",
        {"targets": target.round(1).tolist(), "probes": steps, "chosenError": round(loss, 3)},
    )
    return best


def grade(task: CreativeSession, spec: Record, *, label: str = "grade") -> Record:
    """单次解算保序色调曲线，同一组曲线复用于漫游、主视图与每一帧。"""
    stats = _rgb(render_scene(spec)).reshape(-1, 3)
    reference = _rgb(task.reference).reshape(-1, 3) if task.reference else None
    knots = np.linspace(0, 255, 17)
    curves = []
    # 用软约束的分位数映射，保留黑白端点以免裁切高光和压死暗部。
    for k in range(3):
        if reference is not None:
            p = np.array([0.01, 0.05, 0.2, 0.4, 0.6, 0.8, 0.9, 0.97, 0.995])
            xs = np.quantile(stats[:, k], p)
            ys = np.quantile(reference[:, k], p)
            target = np.interp(knots, np.r_[0, xs, 255], np.r_[0, ys, 255])
        else:
            dark, light = np.percentile(stats.mean(axis=1), [1, 99])
            if light - dark < 32:
                return spec
            target = np.interp(knots, [0, dark, light, 255], [0, 13, 246, 255])
        bounded = np.clip(target, knots - 55, knots + 55)
        curve = 0.35 * knots + 0.65 * bounded
        curve[0], curve[-1] = 0, 255
        curves.append(np.maximum.accumulate(curve.round().astype(int)).tolist())
    result = deepcopy(spec)
    result["effects"]["grade"] = curves
    task.save(
        label,
        {"mode": "reference" if reference is not None else "dynamic-range", "curves": curves},
    )
    return result
