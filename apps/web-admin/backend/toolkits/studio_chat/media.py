"""对话创作的本地图像证据工具。坐标基于校正方向后的原图，顺序为左、上、宽、高。"""

import re
from hashlib import sha256 as content_hash
from io import BytesIO
from struct import iter_unpack

from PIL import Image, ImageChops, ImageStat

from toolkits.studio_chat.media_decode import (
    IMAGE_TYPES,
    MAX_BYTES,
    MAX_SIDE,
    MediaError,
    decode_image,
)

__all__ = [
    "MediaError",
    "decode_image",
    "image_diff",
    "image_locate",
    "image_measure",
    "image_view",
    "media_ingest",
    "review_media",
]

type _Box = tuple[int, int, int, int]


def _box(value: object, image: Image.Image) -> _Box:
    if value is None:
        return 0, 0, image.width, image.height
    if (
        not isinstance(value, (tuple, list))
        or len(value) != 4
        or any(type(n) is not int for n in value)
    ):
        raise MediaError("区域必须是四个整数，依次为左、上、宽、高")
    x, y, w, h = value
    if min(x, y) < 0 or min(w, h) < 1 or x + w > image.width or y + h > image.height:
        raise MediaError("区域为空或超出图片范围")
    return x, y, x + w, y + h


def _bounds(box: _Box | None) -> list[int] | None:
    if box is None:
        return None
    left, top, right, bottom = box
    return [left, top, right - left, bottom - top]


def _metadata(data: bytes, image: Image.Image) -> dict[str, object]:
    return {
        "sha256": content_hash(data).hexdigest(),
        "size": len(data),
        "mediaType": IMAGE_TYPES[str(image.format)],
        "width": image.width,
        "height": image.height,
    }


def media_ingest(data: bytes, media_type: str | None = None) -> dict[str, object]:
    """R1 完整解码。若有声明的 MIME，必须与真实编码匹配。摘要为原始字节摘要。"""
    with decode_image(data) as image:
        result = _metadata(data, image)
        if media_type is not None and media_type != result["mediaType"]:
            raise MediaError("图片声明类型与实际编码不一致")
        return result


def image_view(data: bytes, region: object = None, max_side: int = 1024) -> bytes:
    """R2 先裁切再等比缩小为 PNG，去除原图元数据。禁止隐式补边或放大。"""
    if type(max_side) is not int or not 1 <= max_side <= 2048:
        raise MediaError("预览最长边须为 1 至 2048 的整数")
    with decode_image(data) as image, image.crop(_box(region, image)) as view:
        view.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        output = BytesIO()
        view.save(output, format="PNG")
        if output.tell() > MAX_BYTES:
            raise MediaError("预览超过大小限制，请减小最长边")
        return output.getvalue()


def _sampled_palette(view: Image.Image) -> list[dict[str, object]]:
    # 最多均匀采样 128×128 个原像素，近似色按各通道高四位合并。占比只代表可见样本。
    size = min(view.width, 128), min(view.height, 128)
    groups: dict[tuple[int, int, int], list[int]] = {}
    visible = 0
    with view.resize(size, Image.Resampling.NEAREST) as sample:
        for r, g, b, a in iter_unpack("4B", sample.tobytes()):
            if not a:
                continue
            visible += 1
            totals = groups.setdefault((r >> 4, g >> 4, b >> 4), [0, 0, 0, 0])
            totals[0] += 1
            totals[1] += r
            totals[2] += g
            totals[3] += b
    result: list[dict[str, object]] = []
    for count, *channels in sorted(groups.values(), reverse=True)[:6]:
        color = "#" + "".join(f"{round(value / count):02X}" for value in channels)
        result.append({"color": color, "share": round(count / visible, 4)})
    return result


def image_measure(data: bytes, region: object = None) -> dict[str, object]:
    """R2 统计可见像素的 RGB、16 档灰度直方图与采样主色。完全透明区域不推断颜色。"""
    with decode_image(data) as image:
        box = _box(region, image)
        with image.crop(box) as view, view.getchannel("A") as alpha:
            histogram = alpha.histogram()
            count = view.width * view.height - histogram[0]
            result = _metadata(data, image)
            result.update(
                region=_bounds(box),
                visiblePixels=count,
                opaquePixels=histogram[255],
                transparentPixels=histogram[0],
                meanRgb=None,
                lumaRange=None,
                lumaHistogram=[0] * 16,
                sampledPalette=[],
            )
            if count:
                result["meanRgb"] = [round(v, 2) for v in ImageStat.Stat(view, alpha).mean[:3]]
                result["sampledPalette"] = _sampled_palette(view)
                with view.convert("L") as gray:
                    stats = ImageStat.Stat(gray, alpha)
                    result["lumaRange"] = list(stats.extrema[0])
                    result["lumaHistogram"] = [sum(stats.h[i : i + 16]) for i in range(0, 256, 16)]
            return result


def image_locate(data: bytes, color: str, tolerance: int = 0) -> dict[str, object]:
    """R2 以 RGB 各通道绝对误差定位可见色块的联合包围框，不推断对象身份。"""
    if not isinstance(color, str) or not re.fullmatch(r"#[\da-fA-F]{6}", color, re.ASCII):
        raise MediaError("目标颜色须为 #RRGGBB")
    if type(tolerance) is not int or not 0 <= tolerance <= 255:
        raise MediaError("色差容限须为 0 至 255 的整数")
    with decode_image(data) as image:
        # 各通道匹配时保留原 alpha，完全透明的隐藏颜色不计入可见证据。
        mask = image.getchannel("A")
        for channel, target in enumerate(bytes.fromhex(color[1:])):
            lut = [255 if abs(n - target) <= tolerance else 0 for n in range(256)]
            with image.getchannel(channel) as band, band.point(lut) as matches:
                mask = ImageChops.darker(mask, matches)
        return {
            **_metadata(data, image),
            "color": color.upper(),
            "tolerance": tolerance,
            "matchedPixels": image.width * image.height - mask.histogram()[0],
            "bounds": _bounds(mask.getbbox()),
        }


def _compare(before: Image.Image, after: Image.Image, allowed_region: object) -> dict[str, object]:
    if before.size != after.size:
        raise MediaError("逐像素比较要求两张图片尺寸相同")
    x0, y0, x1, y1 = _box(allowed_region, before)
    # 分条差分控制峰值内存。逐通道并集可发现 alpha 未变化的 RGB 修改及隐藏色变化。
    changed = inside = 0
    left, top, right, bottom = before.width, before.height, 0, 0
    for y in range(0, before.height, 128):
        stop = min(y + 128, before.height)
        strip = (0, y, before.width, stop)
        with before.crop(strip) as a, after.crop(strip) as b:
            r, g, blue, alpha = ImageChops.difference(a, b).split()
            mask = ImageChops.lighter(ImageChops.lighter(r, g), ImageChops.lighter(blue, alpha))
        box = mask.getbbox()
        if box is None:
            continue
        left, top = min(left, box[0]), min(top, box[1] + y)
        right, bottom = max(right, box[2]), max(bottom, box[3] + y)
        changed += mask.width * mask.height - mask.histogram()[0]
        first, last = max(y, y0), min(stop, y1)
        if first < last:
            with mask.crop((x0, first - y, x1, last - y)) as part:
                inside += part.width * part.height - part.histogram()[0]
    return {
        "changedPixels": changed,
        "bounds": _bounds((left, top, right, bottom)) if changed else None,
        "allowedRegion": _bounds((x0, y0, x1, y1)) if allowed_region is not None else None,
        "outsideChangedPixels": changed - inside,
    }


def image_diff(before: bytes, after: bytes, allowed_region: object = None) -> dict[str, object]:
    """R2 统计所有变化和允许区域外的变化，未指定区域则允许全图变化。"""
    with decode_image(before) as source, decode_image(after) as target:
        return {
            "beforeSha256": content_hash(before).hexdigest(),
            **_metadata(after, target),
            **_compare(source, target, allowed_region),
        }


def review_media(
    data: bytes,
    *,
    width: int | None = None,
    height: int | None = None,
    sha256: str | None = None,
    original: bytes | None = None,
    allowed_region: object = None,
) -> dict[str, object]:
    """R5 重开真实图像，核验尺寸、摘要和原稿保护区。不替代模型视觉复核。"""
    for value in (width, height):
        if value is not None and (type(value) is not int or not 1 <= value <= MAX_SIDE):
            raise MediaError("预期尺寸无效")
    if sha256 is not None and (
        not isinstance(sha256, str) or not re.fullmatch("[0-9a-fA-F]{64}", sha256)
    ):
        raise MediaError("预期摘要须为 SHA-256 十六进制字符串")
    if allowed_region is not None and original is None:
        raise MediaError("保护区检查需要原图")
    with decode_image(data) as image:
        result = _metadata(data, image)
        issues: list[str] = []
        if width is not None and width != image.width:
            issues.append("width_mismatch")
        if height is not None and height != image.height:
            issues.append("height_mismatch")
        if sha256 is not None and sha256.lower() != result["sha256"]:
            issues.append("digest_mismatch")
        if image.getbbox() is None:
            issues.append("no_visible_pixels")
        if original is not None:
            with decode_image(original) as source:
                result["beforeSha256"] = content_hash(original).hexdigest()
                if source.size != image.size:
                    issues.append("source_size_mismatch")
                else:
                    diff = _compare(source, image, allowed_region)
                    result["diff"] = diff
                    if diff["outsideChangedPixels"]:
                        issues.append("protected_pixels_changed")
        return {**result, "passed": not issues, "issues": issues, "visualReviewed": False}
