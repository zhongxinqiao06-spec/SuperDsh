"""只解码授权方提供的静态图片字节，校正方向后统一为无元数据的 8 位 RGBA。"""

from io import BytesIO
from struct import error as StructError
from zlib import crc32
from zlib import error as ZlibError

from PIL import Image, ImageOps

MAX_BYTES = 16 * 1024 * 1024
MAX_PIXELS = 16_777_216
MAX_SIDE = 8192
IMAGE_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}


class MediaError(ValueError):
    """输入、区域或图像预算不合规。异常不含原文件内容和服务端路径。"""


def _check_size(width: int, height: int, max_side: int, max_pixels: int) -> None:
    if min(width, height) < 1 or max(width, height) > max_side or width * height > max_pixels:
        raise MediaError("图片尺寸超出像素或单边限制")


def _check_png(data: bytes, max_side: int, max_pixels: int) -> None:
    # 解码前检查尺寸、块数及校验和，防止巨量小块或压缩文本在读取元数据时耗尽资源。
    view = memoryview(data)
    offset = 8
    compressed_metadata = 0
    for chunk in range(4096):
        size = int.from_bytes(view[offset : offset + 4])
        name = data[offset + 4 : offset + 8]
        end = offset + 8 + size
        if end + 4 > len(data) or crc32(view[offset + 4 : end]) != int.from_bytes(
            view[end : end + 4]
        ):
            raise MediaError("PNG 数据不完整或校验失败")
        if chunk == 0:
            if name != b"IHDR" or size != 13:
                raise MediaError("PNG 缺少合法的图像头")
            _check_size(
                int.from_bytes(data[16:20]), int.from_bytes(data[20:24]), max_side, max_pixels
            )
            if data[24] > 8:
                raise MediaError("仅支持单通道位深不超过 8 位的 PNG")
        elif name in {b"IHDR", b"acTL", b"fcTL", b"fdAT"}:
            raise MediaError("仅支持单帧 PNG")
        if name in {b"zTXt", b"iTXt", b"iCCP"}:
            compressed_metadata += 1
            if compressed_metadata > 8:
                raise MediaError("PNG 压缩元数据过多")
        offset = end + 4
        if name == b"IEND":
            if size or offset != len(data):
                raise MediaError("PNG 文件结尾异常")
            return
    raise MediaError("PNG 数据块过多")


def _webp_size(data: bytes) -> tuple[int, int]:
    # WebP 解码器可在 Image.open 阶段分配画布，须在进入插件前按业务上限预检。
    if len(data) < 25 or int.from_bytes(data[4:8], "little") + 8 != len(data):
        raise MediaError("WebP 数据不完整")
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        if data[20] & 0x02:
            raise MediaError("仅支持单帧 WebP")
        return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
    if chunk == b"VP8L" and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        return int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(
            data[28:30], "little"
        ) & 0x3FFF
    raise MediaError("WebP 图像头异常")


def decode_image(
    data: bytes, *, max_pixels: int = MAX_PIXELS, max_side: int = MAX_SIDE
) -> Image.Image:
    """返回调用者负责关闭的 RGBA 像素副本。调用方可缩小预算，不能扩大。"""
    if not isinstance(data, bytes) or not data or len(data) > MAX_BYTES:
        raise MediaError("图片须为非空字节且不超过 16 MiB")
    if (
        type(max_pixels) is not int
        or type(max_side) is not int
        or not 1 <= max_pixels <= MAX_PIXELS
        or not 1 <= max_side <= MAX_SIDE
    ):
        raise MediaError("无效的图像预算")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        _check_png(data, max_side, max_pixels)
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        _check_size(*_webp_size(data), max_side, max_pixels)
    elif not data.startswith(b"\xff\xd8\xff") or not data.endswith(b"\xff\xd9"):
        raise MediaError("请提供完整的 PNG、JPEG 或 WebP 静态图片")
    try:
        with Image.open(BytesIO(data), formats=tuple(IMAGE_TYPES)) as source:
            if source.format not in IMAGE_TYPES or getattr(source, "n_frames", 1) != 1:
                raise MediaError("不支持该图片格式或多帧图片")
            _check_size(source.width, source.height, max_side, max_pixels)
            source.load()
            ImageOps.exif_transpose(source, in_place=True)
            result = source.convert("RGBA")
            result.format = source.format
            result.info.clear()
            return result
    except MediaError:
        raise
    except (
        OSError,
        ValueError,
        TypeError,
        OverflowError,
        StructError,
        IndexError,
        KeyError,
        SyntaxError,
        EOFError,
        ZlibError,
        Image.DecompressionBombError,
    ) as error:
        raise MediaError("无法完整解码图片") from error
