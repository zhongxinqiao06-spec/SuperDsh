"""在图层的实心像素上复算合成结果，同时测量去掉该层、改黑、改白的效果。"""

from base64 import b64decode
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np
from PIL import Image

from toolkits.studio_chat.graphic_layers import (
    MAX_PIXELS,
    MAX_SIDE,
    Gradient,
    GraphicSpec,
    Layer,
    TextLayer,
    shape_bounds,
)
from toolkits.studio_chat.graphics import _font, _gradient, _shape_mask, _text_mask
from toolkits.studio_chat.media_decode import decode_image


@dataclass
class Measurement:
    """visible 表示像素贡献率，文字的 contrast 同时考虑整行和局部低十分位。"""

    layer: Layer
    box: list[int]
    visible: float
    contrast: float
    best_color: str
    best_ratio: float
    weak_box: list[int] | None = None


def _masks(
    spec: GraphicSpec, targets: set[str] | None = None
) -> Iterator[tuple[Layer, int, int, Image.Image]]:
    font = None
    for layer in spec.layers:
        if targets is not None and layer.id not in targets:
            continue
        if isinstance(layer, TextLayer):
            font = font or _font()
            x, y = layer.x, layer.y
            mask = _text_mask(layer, font, (spec.width, spec.height))
        else:
            x, y, w, h = region = shape_bounds(layer, spec.width, spec.height)
            mask = (
                Image.new("L", (w, h), 255)
                if isinstance(layer, Gradient)
                else _shape_mask(layer, region)
            )
        with mask:
            yield layer, x, y, mask


def _alternatives(
    spec: GraphicSpec, xs: np.ndarray, ys: np.ndarray, owners: np.ndarray
) -> np.ndarray:
    # 每个采样点只替换它要检查的那一层，保留所有前后景遮挡。
    # 三条稀疏像素带共用同一遍图层遍历，避免为每个标题重复渲染整幅图。
    with Image.new("RGBA", (len(xs), 3), spec.background) as canvas:
        for index, (layer, x, y, mask) in enumerate(_masks(spec)):
            inside = (xs >= x) & (xs < x + mask.width) & (ys >= y) & (ys < y + mask.height)
            if not inside.any():
                continue
            row, col = ys[inside] - y, xs[inside] - x
            coverage = np.asarray(mask)[row, col]
            pixels = np.zeros((3, len(xs), 4), dtype=np.uint8)
            if isinstance(layer, Gradient):
                with _gradient(layer) as ramp:
                    pixels[:, inside] = np.asarray(ramp)[row, col]
            else:
                color = tuple(bytes.fromhex(layer.fill[1:].ljust(8, "f")))
                pixels[:, inside, :3] = color[:3]
                pixels[:, inside, 3] = (coverage.astype(np.uint16) * color[3] + 127) // 255
            own = owners == index
            pixels[0, own, 3] = 0
            pixels[1, own, :3] = 0
            pixels[2, own, :3] = 255
            pixels[1:, own, 3] = coverage[own[inside]]
            with Image.fromarray(pixels) as tile:
                canvas.alpha_composite(tile)
        return np.asarray(canvas)


def _ratios(colors: np.ndarray) -> np.ndarray:
    # 与屏幕查看一致，以白色承托透明像素，转线性 sRGB 后求相对亮度。
    alpha = colors[:, :, 3:].astype(np.float64) / 255
    srgb = colors[:, :, :3] / 255 * alpha + (1 - alpha)
    linear = np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)
    light = linear @ [0.2126, 0.7152, 0.0722] + 0.05
    return np.maximum(light[0], light[1:]) / np.minimum(light[0], light[1:])


def _sample_points(mask: Image.Image) -> tuple[np.ndarray, np.ndarray]:
    # 抗锯齿边缘不代表文字本色，细字以本层最大覆盖度为准。
    low, high = mask.getextrema()
    if not isinstance(high, int) or not high:
        raise ValueError("图层缺少可测量的像素")
    if low == high:
        count = mask.width * mask.height
        return np.divmod(np.linspace(0, count - 1, min(512, count), dtype=int), mask.width)
    core = np.asarray(mask) >= high * 0.94
    # 先确定样本所在行，再取行内列号。避免为四百万像素创建完整 int64 坐标数组。
    totals = np.cumsum(np.count_nonzero(core, axis=1))
    count = int(totals[-1])
    if count <= 8192:
        indices = np.flatnonzero(core)
        if count > 512:
            indices = indices[np.linspace(0, count - 1, 512, dtype=int)]
        return np.divmod(indices, mask.width)
    ranks = np.linspace(0, count - 1, 512, dtype=int)
    rows = np.searchsorted(totals, ranks, side="right")
    cols = np.empty_like(rows)
    for row in np.unique(rows):
        selected = rows == row
        start = totals[row - 1] if row else 0
        cols[selected] = np.flatnonzero(core[row])[ranks[selected] - start]
    return rows, cols


def _text_contrast(
    values: np.ndarray, xs: np.ndarray, ys: np.ndarray, box: list[int]
) -> tuple[np.ndarray, list[int] | None]:
    """横向分段复测，避免一长行中局部字形落在异色图形上却被整行统计淹没。"""
    scores = np.quantile(values, 0.1, axis=1)
    left, _, width, height = box
    # 不用单个极端像素否决整行。每段近一字宽，长文本上限 24 段，稀疏段沿用整行。
    count = min(24, width // max(height, 1), len(xs) // 12)
    weak = None
    if count > 1:
        groups = (xs - left) * count // width
        for group in np.unique(groups):
            mask = groups == group
            if np.count_nonzero(mask) < 12:
                continue
            local = np.quantile(values[:, mask], 0.1, axis=1)
            if local[2] < scores[2]:
                x, y = xs[mask], ys[mask]
                weak = [int(x.min()), int(y.min()), int(np.ptp(x)) + 1, int(np.ptp(y)) + 1]
            # 黑白替色也必须在相同的全部区域满足阈值，防止用换色转移问题。
            scores = np.minimum(scores, local)
    return scores, weak


def measure_layers(
    image: Image.Image, document: dict[str, object], spec: GraphicSpec, targets: set[str]
) -> Iterator[Measurement]:
    """每层至多取 512 个高覆盖像素。坐标转换只在读取整图及报告位置时进行。"""
    region = document.get("region")
    ox, oy = region[:2] if isinstance(region, list) else (0, 0)
    points = []
    ranges = []
    cursor = 0
    indexes = {layer.id: i for i, layer in enumerate(spec.layers)}
    for layer, x, y, mask in _masks(spec, targets):
        rows, cols = _sample_points(mask)
        points.append(np.stack([cols + x, rows + y, np.full(len(rows), indexes[layer.id])]))
        ranges.append(
            (layer, [ox + x, oy + y, mask.width, mask.height], slice(cursor, cursor + len(rows)))
        )
        cursor += len(rows)
    if not points:
        return
    xs, ys, owners = np.concatenate(points, axis=1)
    alternatives = _alternatives(spec, xs, ys, owners)
    gx, gy = xs + ox, ys + oy
    base = document.get("basePng")
    if isinstance(base, str):
        with decode_image(
            b64decode(base, validate=True), max_pixels=MAX_PIXELS, max_side=MAX_SIDE
        ) as backdrop:
            samples = np.asarray(backdrop)[gy, gx]
            with Image.fromarray(np.tile(samples, (3, 1, 1))) as strip:
                with Image.fromarray(alternatives) as overlay:
                    strip.alpha_composite(overlay)
                alternatives = np.asarray(strip)
    actual = np.asarray(image)[gy, gx]
    ratios = _ratios(np.concatenate((alternatives, actual[None]), axis=0))
    changed = np.any(actual != alternatives[0], axis=1)
    for layer, box, span in ranges:
        weak = None
        if isinstance(layer, TextLayer):
            scores, weak = _text_contrast(ratios[:, span], gx[span], gy[span], box)
            black, white, current = scores
        else:
            black, white, current = np.quantile(ratios[:, span], 0.1, axis=1)
        yield Measurement(
            layer,
            box,
            float(changed[span].mean()),
            float(current),
            "#000000" if black >= white else "#FFFFFF",
            float(max(black, white)),
            weak,
        )
