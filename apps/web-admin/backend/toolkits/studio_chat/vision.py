"""给文本智能体的空间证据。所有图框均以方向校正后的整图像素表示。"""

import numpy as np
from PIL import Image

from toolkits.studio_chat.media import _bounds, _box, _metadata, _sampled_palette
from toolkits.studio_chat.media_decode import decode_image


def _regions(score: np.ndarray, bounds: tuple[int, int, int, int]) -> list[list[int]]:
    """把偏离整体颜色或边缘密集的小块聚合，最多报告三个高分连通区域。"""
    height, width = score.shape
    left, top, right, bottom = bounds
    sx, sy = (right - left) / width, (bottom - top) / height
    # 先降到约 48×48 个块，再做四连通聚合。平坦图或微小噪声不强行框选。
    step = max(1, max(width, height) // 48)
    ys = np.arange(0, height, step)
    xs = np.arange(0, width, step)
    sums = np.add.reduceat(np.add.reduceat(score, ys, axis=0), xs, axis=1)
    counts = np.outer(np.diff(np.append(ys, height)), np.diff(np.append(xs, width)))
    means = sums / counts
    candidates = set(zip(*np.where(means > max(36.0, means.mean() + means.std())), strict=True))
    groups: list[tuple[float, list[int]]] = []
    while candidates:
        stack = [candidates.pop()]
        x0, y0, x1, y1, total = width, height, 0, 0, 0.0
        while stack:
            row, col = stack.pop()
            total += float(sums[row, col])
            x, y = int(xs[col]), int(ys[row])
            x0, y0 = min(x0, x), min(y0, y)
            x1, y1 = max(x1, min(width, x + step)), max(y1, min(height, y + step))
            for cell in ((row - 1, col), (row + 1, col), (row, col - 1), (row, col + 1)):
                if cell in candidates:
                    candidates.remove(cell)
                    stack.append(cell)
        a, b = round(x0 * sx), round(y0 * sy)
        groups.append((total, [left + a, top + b, round(x1 * sx) - a, round(y1 * sy) - b]))
    return [box for _, box in sorted(groups, reverse=True)[:3]]


def image_evidence(data: bytes, region: object = None) -> dict[str, object]:
    """按选区返回主色、九宫格与近似显著区域。小图的网格不超过原始像素数。"""
    with decode_image(data) as image:
        box = _box(region, image)
        result = _metadata(data, image)
        with image.crop(box) as view:
            result.update(region=_bounds(box), palette=_sampled_palette(view))
            view.thumbnail((256, 256), Image.Resampling.BOX)
            pixels = np.asarray(view, dtype=np.float32)
            width, height = view.size
    # 预乘透明度，避免隐藏的 RGB 产生虚假边缘。保留 alpha 以捕捉透明轮廓。
    pixels[:, :, :3] *= pixels[:, :, 3:] / 255
    dx = np.abs(np.diff(pixels, axis=1, prepend=pixels[:, :1])).max(axis=2)
    dy = np.abs(np.diff(pixels, axis=0, prepend=pixels[:1])).max(axis=2)
    edges = np.maximum(dx, dy)
    distance = np.abs(pixels - np.median(pixels, axis=(0, 1))).max(axis=2)
    rows, cols = min(3, height), min(3, width)
    grid = []
    for row in range(rows):
        for col in range(cols):
            y = slice(row * height // rows, (row + 1) * height // rows)
            x = slice(col * width // cols, (col + 1) * width // cols)
            rgba = pixels[y, x].mean(axis=(0, 1))
            color = None
            if rgba[3] > 0:
                color = "#" + "".join(f"{round(float(v)):02X}" for v in rgba[:3] * 255 / rgba[3])
            grid.append(
                [color, round(float(rgba[3] / 255), 3), round(float((edges[y, x] >= 24).mean()), 3)]
            )
    result.update(
        sampleSize=[width, height],
        grid={
            "rows": rows,
            "columns": cols,
            "fields": ["rgb", "opacity", "edgeShare"],
            "cells": grid,
        },
        edgeShare=round(float((edges >= 24).mean()), 4),
        verticalEdgeShare=round(float((dx >= 24).mean()), 4),
        horizontalEdgeShare=round(float((dy >= 24).mean()), 4),
        salientRegions=_regions(distance * 0.7 + edges * 0.6, box),
        limits="按行从左到右。显著框为整图 [x,y,w,h]，仅反映采样色差与边缘，不能识别物体或文字。",
    )
    return result
