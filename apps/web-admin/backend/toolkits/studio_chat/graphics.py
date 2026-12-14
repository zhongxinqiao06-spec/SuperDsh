"""对话创作的 CPU 绘图工具。只处理声明式图层和调用方已授权的图像字节。"""

from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from toolkits.studio_chat.graphic_layers import (
    MAX_PIXELS,
    MAX_SIDE,
    Ellipse,
    Gradient,
    GraphicSpec,
    Polygon,
    Polyline,
    Rectangle,
    TextLayer,
    checked_region,
    parse_spec,
    shape_bounds,
)
from toolkits.studio_chat.media_decode import MAX_BYTES, decode_image

# 与 Linux 运行镜像的独立简体字库和 Windows 开发机对齐。只读取固定候选。
_FONTS = (
    Path("/usr/local/share/fonts/superdsh-cjk/NotoSansCJKsc-Regular.otf"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    Path("C:/Windows/Fonts/msyh.ttc"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
)


@dataclass(frozen=True)
class GraphicResult:
    """无损预览与可复编来源。局部修订和对照图仅按摘要引用原始输入。"""

    png: bytes
    source: dict[str, object]
    width: int
    height: int


def _font() -> ImageFont.FreeTypeFont:
    for path in _FONTS:
        if not path.is_absolute() or not path.is_file():
            continue
        try:
            if path.name == "NotoSansCJK-Regular.ttc":
                for index in range(12):
                    face = ImageFont.truetype(path, 32, index=index)
                    if face.getname()[0] == "Noto Sans CJK SC":
                        return face
            else:
                return ImageFont.truetype(path, 32)
        except OSError:
            continue
    default = ImageFont.load_default(size=32)
    if not isinstance(default, ImageFont.FreeTypeFont):
        raise ValueError("运行环境没有可用的矢量字体")
    return default


def _text_mask(item: TextLayer, font: ImageFont.FreeTypeFont, size: tuple[int, int]) -> Image.Image:
    # 用固定字号比对该字体的缺字框，不把引擎成功返回方框当成可读字形。
    missing = bytes(font.getmask("\U0010ffff"))
    for char in dict.fromkeys(item.text):
        if char != " " and bytes(font.getmask(char)) == missing:
            raise ValueError(f"运行环境字体缺少字形 U+{ord(char):04X}")
    face = font.font_variant(size=item.size)
    left, top, right, bottom = (int(v) for v in face.getbbox(item.text))
    width, height = right - left, bottom - top
    if min(width, height) < 1 or item.x + width > size[0] or item.y + height > size[1]:
        raise ValueError(f"文字图层 {item.id} 超出画布或没有可见字形")
    mask = Image.new("L", (width, height))
    ImageDraw.Draw(mask).text((-left, -top), item.text, font=face, fill=255)
    return mask


def _shape_mask(
    item: Rectangle | Ellipse | Polygon | Polyline, region: tuple[int, int, int, int]
) -> Image.Image:
    # 仅对图元覆盖区域进行二倍采样，避免为每个小物件分配整幅高分辨率缓冲。
    x, y, w, h = region
    if isinstance(item, Rectangle) and not item.radius:
        return Image.new("L", (w, h), 255)
    with Image.new("L", (2 * w, 2 * h)) as mask:
        draw = ImageDraw.Draw(mask)
        box = (0, 0, mask.width - 1, mask.height - 1)
        if isinstance(item, Rectangle):
            draw.rounded_rectangle(box, radius=item.radius * 2, fill=255)
        elif isinstance(item, Ellipse):
            draw.ellipse(box, fill=255)
        else:
            points = [(2 * (a - x), 2 * (b - y)) for a, b in item.points]
            if isinstance(item, Polygon):
                draw.polygon(points, fill=255)
            else:
                draw.line(points, fill=255, width=item.width * 2, joint="curve")
        return mask.resize((w, h), Image.Resampling.LANCZOS)


def _gradient(item: Gradient) -> Image.Image:
    # 只计算一条色带。按轴上像素间隔整数舍入，首尾像素精确取输入 RGBA。
    _, _, width, height = item.box
    strip = (width, 1) if item.axis == "x" else (1, height)
    steps = max(strip) - 1
    start = bytes.fromhex(item.fill[1:].ljust(8, "f"))
    end = bytes.fromhex(item.end_fill[1:].ljust(8, "f"))
    data = bytes(
        (a * (steps - pos) + b * pos + steps // 2) // steps
        for pos in range(steps + 1)
        for a, b in zip(start, end, strict=True)
    )
    with Image.frombytes("RGBA", strip, data) as ramp:
        return ramp.resize((width, height), Image.Resampling.NEAREST)


def _render(spec: GraphicSpec) -> Image.Image:
    canvas = Image.new("RGBA", (spec.width, spec.height), spec.background)
    font = None
    try:
        for layer in spec.layers:
            if isinstance(layer, Gradient):
                with _gradient(layer) as ramp:
                    canvas.alpha_composite(ramp, (layer.box[0], layer.box[1]))
                continue
            if isinstance(layer, TextLayer):
                font = font or _font()
                x, y = layer.x, layer.y
                mask = _text_mask(layer, font, canvas.size)
            else:
                region = shape_bounds(layer, *canvas.size)
                x, y = region[:2]
                mask = _shape_mask(layer, region)
            with mask, Image.new("RGBA", mask.size, layer.fill) as tile:
                alpha = int(layer.fill[7:], 16) if len(layer.fill) == 9 else 255
                if alpha == 255:
                    tile.putalpha(mask)
                else:
                    with mask.point([(p * alpha + 127) // 255 for p in range(256)]) as opacity:
                        tile.putalpha(opacity)
                canvas.alpha_composite(tile, (x, y))
        return canvas
    except Exception:
        canvas.close()
        raise


def _result(image: Image.Image, source: dict[str, object]) -> GraphicResult:
    with BytesIO() as target:
        image.save(target, format="PNG")
        if target.tell() > MAX_BYTES:
            raise ValueError("PNG 超出后续可读取的大小，请降低分辨率")
        return GraphicResult(target.getvalue(), source, image.width, image.height)


def graphic_draw(spec: dict[str, object]) -> GraphicResult:
    """按图层顺序绘制 PNG。source 可直接传回本函数，输入对象不会被改写。"""
    parsed = parse_spec(spec)
    with _render(parsed) as canvas:
        return _result(canvas, parsed.model_dump(mode="json", by_alias=True))


def raster_edit(source: bytes, region: list[int], spec: dict[str, object]) -> GraphicResult:
    """在 EXIF 校正后的指定区域叠加同尺寸局部稿，保护区保持原 RGBA 像素。"""
    parsed = parse_spec(spec)
    with decode_image(source, max_pixels=MAX_PIXELS, max_side=MAX_SIDE) as image:
        x, y, w, h = checked_region(region, *image.size)
        if (parsed.width, parsed.height) != (w, h):
            raise ValueError("局部稿尺寸必须等于选区宽高")
        with _render(parsed) as patch:
            image.alpha_composite(patch, (x, y))
        return _result(
            image,
            {
                "sourceSha256": sha256(source).hexdigest(),
                "region": [x, y, w, h],
                "spec": parsed.model_dump(mode="json", by_alias=True),
            },
        )


def proof_sheet(sources: Sequence[bytes]) -> GraphicResult:
    """按输入顺序等比排版 2～6 张候选，逐张解码与释放，不把选中等同于采用。"""
    if not 2 <= len(sources) <= 6:
        raise ValueError("对照图需要 2～6 张图片")
    cols = 2 if len(sources) in (2, 4) else 3
    rows = (len(sources) + cols - 1) // cols
    cell_w, cell_h, gap = 384, 256, 12
    size = (cols * (cell_w + gap) + gap, rows * (cell_h + gap) + gap)
    digests = []
    with Image.new("RGBA", size, "#eeeeee") as sheet:
        for index, data in enumerate(sources):
            with decode_image(data, max_pixels=MAX_PIXELS, max_side=MAX_SIDE) as image:
                image.thumbnail((cell_w, cell_h), Image.Resampling.LANCZOS)
                x = gap + index % cols * (cell_w + gap) + (cell_w - image.width) // 2
                y = gap + index // cols * (cell_h + gap) + (cell_h - image.height) // 2
                sheet.alpha_composite(image, (x, y))
                digests.append(sha256(data).hexdigest())
        return _result(sheet, {"sourceSha256": digests})
