"""在主体框内估计独立的参考图剪影，比较成形后网格的真实像素投影。"""

from collections.abc import Sequence

import numpy as np
from PIL import Image, ImageFilter

from toolkits.studio_chat.craft_outline import _runs, _threshold
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.media_decode import MediaError, decode_image
from toolkits.studio_chat.scene_geometry import prepare
from toolkits.studio_chat.scene_raster import project


def _components(mask: np.ndarray) -> list[np.ndarray]:
    """按扫描线合并八邻域连通片，仅保留最大几片，避免为每个噪点展开整图。"""
    label = np.zeros(mask.shape, np.int32)
    parents = [0]

    def root(i: int) -> int:
        while i != parents[i]:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    for y, line in enumerate(mask):
        for a, b in _runs(line):
            above = label[y - 1, max(0, a - 1) : b + 1] if y else ()
            neighbors = {root(int(i)) for i in above if i}
            if neighbors:
                k = min(neighbors)
                for i in neighbors:
                    parents[i] = k
            else:
                k = len(parents)
                parents.append(k)
            label[y, a:b] = k
    classes = np.array([root(i) for i in range(len(parents))])[label]
    area = np.bincount(classes.ravel())
    area[0] = 0
    return [classes == k for k in np.argsort(-area)[:8] if area[k] >= max(8, mask.size * 0.004)]


def _foreground(crop: Image.Image) -> tuple[np.ndarray, float] | None:
    # 沿短轴拟合边缘背景的缓慢变化，防止渐变天空或暗角并入主体。
    p = np.asarray(crop.filter(ImageFilter.GaussianBlur(0.85)), dtype=float)
    h, w = p.shape[:2]
    band = max(1, h // 30)
    top, bottom = [np.median(q, axis=(0, 1)) for q in (p[:band], p[-band:])]
    bg = np.linspace(top, bottom, h)[:, None, :]
    score = np.linalg.norm(p - bg, axis=2) / np.sqrt(3)
    peak = float(np.percentile(score, 92))
    if peak < 12:
        return None
    threshold = max(9.0, _threshold(score) * 0.68)
    field = Image.fromarray((score > threshold).astype(np.uint8) * 255)
    mask = np.asarray(field.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MinFilter(3))) > 0
    if not 0.025 < mask.mean() < 0.86:
        return None
    parts = _components(mask)
    if not parts:
        return None
    yy, xx = np.ogrid[:h, :w]
    center = np.maximum(0.1, 1 - ((xx / w - 0.5) ** 2 + (yy / h - 0.5) ** 2) * 2.4)
    parts.sort(key=lambda item: float(center[item].sum()), reverse=True)
    selected = parts[0]
    if selected.mean() < 0.025 or selected.sum() < mask.sum() * 0.36:
        return None
    # 细颈、透明渐隐可能把附肢分成另一片。仅在相邻端部接近且未贴框时保留，
    # 不为中间没有可见证据的区域插值补画像素。
    y, x = np.nonzero(selected)
    for other in parts[1:]:
        v, u = np.nonzero(other)
        if u.min() <= 0 or u.max() >= w - 1 or v.min() <= 0 or v.max() >= h - 1:
            continue
        if u.min() > x.max():
            ax = x >= x.max() - w * 0.05
            bx = u <= u.min() + w * 0.05
        elif u.max() < x.min():
            ax = x <= x.min() + w * 0.05
            bx = u >= u.max() - w * 0.05
        else:
            continue
        if (
            abs(np.median(x[ax]) - np.median(u[bx])) < w * 0.18
            and abs(np.median(y[ax]) - np.median(v[bx])) < h * 0.20
        ):
            selected |= other
    touch = np.concatenate((selected[0], selected[-1], selected[:, 0], selected[:, -1])).mean()
    fraction = selected.sum() / mask.sum()
    separation = (np.median(score[selected]) - np.median(score[~selected])) / peak
    confidence = float(np.clip(fraction * 0.48 + min(1, separation) * 0.52 - touch, 0, 1))
    if confidence < 0.48 or np.ptp(x) < w * 0.28 or np.ptp(y) < h * 0.15:
        return None
    return selected, round(confidence, 4)


def _sections(mask: np.ndarray, x0: int, y0: int, *, solid: bool = False) -> list[list[int]]:
    """长轴切片在画板上以半开区间表示，短轴边界取局部中位数抑制零星亮点。"""
    occupied = np.flatnonzero(mask.any(axis=0))
    spans = []
    for band in np.array_split(occupied, min(21, len(occupied))):
        cuts = []
        for index in band:
            runs = _runs(mask[:, index])
            primary = max(runs, key=lambda span: span[1] - span[0])
            # 若大部分像素属于同一截面，舍弃分离的小突刺；双边轮廓保留两缘。
            # 外轮廓可跨越两条分离边缘，实体半径则必须有连续支撑。
            # 防止分叉、附属件乃至穿插背景被放样为主轴上的大块肿胀。
            if solid or primary[1] - primary[0] >= 0.60 * mask[:, index].sum():
                cuts.append(primary)
            else:
                cuts.append((runs[0][0], runs[-1][1]))
        start, stop = np.median(cuts, axis=0)
        spans.append(
            [round(2 * (x0 + np.median(band)) + 1), round(2 * (y0 + start)), round(2 * (y0 + stop))]
        )
    for i in range(1, len(spans) - 1):
        for j in (1, 2):
            lo, hi = sorted((spans[i - 1][j], spans[i + 1][j]))
            spans[i][j] = max(lo - 4, min(hi + 4, spans[i][j]))
    return spans


def silhouette(
    reference: bytes | None,
    rect: Sequence[float],
    spec: Record | None = None,
    *,
    solid: bool = False,
) -> Record:
    """在 1200×700 画板中测量长轴截面。可选传入仅含主体的工程，误差为 1−剪影交并比。"""
    if not reference or len(rect) != 4 or not np.isfinite(rect).all():
        return {}
    x0, y0, x1, y1 = [round(v / 2) for v in rect]
    if min(x0, y0) < 0 or x1 > 600 or y1 > 350 or min(x1 - x0, y1 - y0) < 16:
        return {}
    try:
        with decode_image(reference) as img:
            crop = (
                img.convert("RGB")
                .resize((600, 350), Image.Resampling.LANCZOS)
                .crop((x0, y0, x1, y1))
            )
    except MediaError:
        # 图片入口会单独报告解码失败。缺少可用图像时不可为几何比较编造分数。
        return {}
    vertical = crop.height > crop.width
    measured = _foreground(crop.transpose(Image.Transpose.TRANSPOSE) if vertical else crop)
    if measured is None:
        return {}
    mask, confidence = measured
    spans = _sections(mask, y0 if vertical else x0, x0 if vertical else y0, solid=solid)
    if vertical:
        mask = mask.T
    y, x = np.nonzero(mask)
    data: Record = {
        "axis": "y" if vertical else "x",
        "confidence": confidence,
        "sections": spans,
        "widest": max(spans, key=lambda row: row[2] - row[1]),
        "bounds": [
            2 * (x0 + int(x.min())),
            2 * (y0 + int(y.min())),
            2 * (x0 + int(x.max()) + 1),
            2 * (y0 + int(y.max()) + 1),
        ],
    }
    if spec is not None:
        scene, geometry = prepare({**spec, "width": 600, "height": 350, "samples": 1})
        projected = project(scene, geometry).face.reshape(350, 600) >= 0
        # 矩形以外的错误几何也计入并集；透明物件按真实网格而非着色亮度测量。
        overlap = np.count_nonzero(projected[y0:y1, x0:x1] & mask)
        area = int(mask.sum())
        total = int(projected.sum())
        data["error"] = round(float(1 - overlap / (area + total - overlap)), 5)
        data["areaRatio"] = round(total / area, 4)
    return data
