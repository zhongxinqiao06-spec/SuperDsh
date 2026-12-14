"""参考图提供可测的剪影约束。只导出几何统计，不将原图投影进三维工程。"""

from io import BytesIO

import numpy as np
from PIL import Image, ImageFilter


def _runs(column: np.ndarray) -> list[tuple[int, int]]:
    hits = np.flatnonzero(np.diff(np.r_[False, column, False]))
    return [(int(a), int(b)) for a, b in hits.reshape(-1, 2)]


def _threshold(scores: np.ndarray) -> float:
    """Otsu 类间方差，适配亮主体、暗主体和异色主体。"""
    histogram = np.bincount(np.clip(scores, 0, 255).astype(np.uint8).ravel(), minlength=256)
    weight = np.cumsum(histogram) / histogram.sum()
    moment = np.cumsum(histogram * np.arange(256)) / histogram.sum()
    score = (moment[-1] * weight - moment) ** 2 / np.maximum(weight * (1 - weight), 1e-12)
    return float(score.argmax())


def outline(data: bytes | None, rect: list[float]) -> list[list[float]]:
    """估计最长连续横截面，以中线向两端追踪，忽略游离光斑和细小突起。"""
    if data is None:
        return []
    x0, y0, x1, y1 = [round(x / 2) for x in rect]
    if x1 - x0 < 1.25 * (y1 - y0) or min(x1 - x0, y1 - y0) < 16:
        return []
    with Image.open(BytesIO(data)) as picture:
        crop = (
            picture.convert("RGB")
            .resize((600, 350), Image.Resampling.LANCZOS)
            .crop((x0, y0, x1, y1))
        )
        pixels = np.asarray(crop.filter(ImageFilter.GaussianBlur(1.2)), dtype=float)
    boundary = np.vstack((pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]))
    scores = np.linalg.norm(pixels - np.median(boundary, axis=0), axis=2) / np.sqrt(3.0)
    level = _threshold(scores)
    if np.percentile(scores, 90) < 12:
        return []
    edge = np.linalg.norm(boundary - np.median(boundary, axis=0), axis=1) / np.sqrt(3.0)
    mask = scores > min(level * 0.7, max(np.median(edge), level * 0.5))
    if not 0.03 < mask.mean() < 0.72:
        return []
    # 闭运算消除点阵、条纹构成的小孔，不连接彼此分离的物体。
    field = Image.fromarray(mask.astype(np.uint8) * 255)
    mask = np.asarray(field.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MinFilter(5))) > 0
    h, w = mask.shape
    spans = [_runs(col) for col in mask.T]
    candidates = [
        (b - a, x, a, b) for x, group in enumerate(spans) for a, b in group if 0.1 * w < x < 0.9 * w
    ]
    if not candidates:
        return []
    _, root, lo, hi = max(candidates)
    trace = {root: (lo, hi)}
    for step in (-1, 1):
        last = root
        for index in range(root + step, w if step > 0 else -1, step):
            a, b = trace[last]
            near = [(u, v) for u, v in spans[index] if u < b + 3 and v > a - 3]
            if near:
                trace[index] = max(near, key=lambda p: min(b, p[1]) - max(a, p[0]))
                last = index
            if abs(index - last) > max(3, w * 0.025):
                break
    xs = sorted(trace)
    if len(xs) < w * 0.44:
        return []
    bounds = np.array([trace[x] for x in xs], float)
    # 以滑动窗口去掉孤立毛刺，附属零件仍由模型独立建模。
    top, bottom = bounds.T
    radius = max(2, len(xs) // 22)
    filtered = []
    for axis, values in enumerate((top, bottom)):
        base = np.percentile(
            np.lib.stride_tricks.sliding_window_view(
                np.pad(values, radius, mode="edge"), 2 * radius + 1
            ),
            70 if not axis else 30,
            axis=-1,
        )
        delta = values - base
        filtered.append(base + np.clip(delta, -0.042 * h, 0.042 * h))
    heights = filtered[1] - filtered[0]
    maximum = float(np.percentile(heights, 90))
    if maximum < 5 or maximum > 0.97 * h:
        return []
    # 用局部中位数去掉异常突刺。对上下边界分别做稳健样条平滑，避免把附肢并入躯干。
    delta = np.diff(np.eye(len(xs)), 2, axis=0)
    penalty = (max(2, len(xs) / 32) ** 4) * (delta.T @ delta)
    for side in (0, 1):
        raw = filtered[side]
        weight = np.ones(len(xs))
        curve = raw
        for _ in range(4):
            curve = np.linalg.solve(np.diag(weight) + penalty, raw * weight)
            residual = np.abs(raw - curve)
            weight = 1 / (1 + (residual / max(1, float(np.median(residual) * 2))) ** 2)
        filtered[side] = curve
    heights = filtered[1] - filtered[0]
    result = []
    for i in np.unique(
        np.round((0.5 - 0.5 * np.cos(np.linspace(0, np.pi, 21))) * (len(xs) - 1)).astype(int)
    ):
        center = (filtered[0][i] + filtered[1][i]) * 0.5
        half = max(1.0, heights[i])
        result.append([float(2 * (x0 + xs[i])), round(2 * (y0 + center), 1), round(half, 1)])
    return result
