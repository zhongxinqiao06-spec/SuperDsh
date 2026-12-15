"""将当前会话的静态 PNG 编入可重开的程序，工作稿保留原始引用。"""

import re
from base64 import b64encode
from io import BytesIO
from math import sqrt
from typing import Any

from PIL import Image

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.media_decode import MediaError, decode_image
from toolkits.studio_chat.program import reject
from toolkits.studio_chat.workspace import Workspace, encode

_MAX_IMAGES = 4
_MAX_INPUT = 32 * 1024 * 1024
_MAX_BYTES = 128 * 1024
_MAX_PIXELS = 32 * 1024 * 1024
# 跳过注释，整段匹配字符串而不读取模板、转义内容或字符串内嵌的另一对引号。
_TOKEN = re.compile(
    r"""//[^\r\n]*|/\*[\s\S]*?(?:\*/|\Z)|'(?:\\[\s\S]|[^'\\])*+'|"""
    r""""(?:\\[\s\S]|[^"\\])*+"|\x60(?:\\[\s\S]|[^\x60\\])*+\x60|\bstudio:image_"""
)
_LITERAL = re.compile(r"""(['"])studio:(image_[0-9a-f]{64})\1""")


def _find(parts: list[list[str]]) -> dict[str, list[tuple[int, int, str]]]:
    matches: dict[str, list[tuple[int, int, str]]] = {}
    for name, code in parts:
        if "studio:" not in code:
            continue
        for token in _TOKEN.finditer(code):
            text = token.group()
            if text.startswith("/") or (
                not text[1:].startswith("studio:") and "studio:image_" not in text
            ):
                continue
            literal = _LITERAL.fullmatch(text)
            if not literal:
                reject(
                    f"模块 {name} 仅支持单引号或双引号包裹的完整 'studio:image_…' 本会话图片引用。"
                )
            matches.setdefault(name, []).append((*token.span(), literal[2]))
    return matches


def _fit(image: Image.Image, original: bytes, limit: int) -> bytes:
    """预算内保留原始字节，超限时从解码后的原图等比重采样，避免多次缩放累积误差。"""
    if len(original) <= limit:
        return original
    ratio = min(1.0, sqrt(limit / len(original)))
    for _ in range(7):
        size = max(1, round(image.width * ratio)), max(1, round(image.height * ratio))
        with (
            image.resize(size, Image.Resampling.LANCZOS, reducing_gap=2) as reduced,
            BytesIO() as stream,
        ):
            reduced.save(stream, "PNG")
            if stream.tell() <= limit:
                return stream.getvalue()
            ratio *= 0.94 * sqrt(limit / stream.tell())
    reject("无法在内联图片预算内保留此图，请改用较小尺寸。")


def _images(
    space: Workspace, refs: list[str], limit: int, saved: dict[str, str] | None
) -> tuple[dict[str, bytes], list[dict[str, Any]]]:
    images: dict[str, bytes] = {}
    details = []
    total = pixels = 0
    for ref in refs:
        try:
            data = space.preview(ref)
            total += len(data)
            if total > _MAX_INPUT:
                reject("内联图片原始文件合计不能超过 32 MiB。")
            with decode_image(data) as image:
                if image.format != "PNG":
                    reject("仅支持本会话生成的静态 PNG 图片。")
                pixels += image.width * image.height
                if pixels > _MAX_PIXELS:
                    reject("内联图片原始像素合计不能超过 33554432。")
                if saved is not None:
                    # 历史版本只重读试玩时冻结的图，不依赖新版本图像库的编码结果。
                    png = space.read(saved[ref], limit)
                    with decode_image(png) as frozen:
                        if frozen.format != "PNG":
                            raise DomainError(409, "内联图片记录已损坏。")
                else:
                    png = _fit(image, data, limit)
                images[ref] = png
                details.append(
                    {
                        "ref": ref,
                        "bytes": len(png),
                        "sourceWidth": image.width,
                        "sourceHeight": image.height,
                        "width": int.from_bytes(png[16:20]),
                        "height": int.from_bytes(png[20:24]),
                        "resized": png != data,
                    }
                )
        except MediaError:
            reject("内联图片解码失败，请使用本会话的完整静态 PNG。")
        except DomainError as exc:
            if exc.status == 404 and saved is None:
                reject("内联图片不可用，请复制本会话中已生成的完整 image_ 引用。")
            raise
    return images, details


def _rewrite(
    parts: list[list[str]],
    matches: dict[str, list[tuple[int, int, str]]],
    values: dict[str, str],
) -> list[list[str]]:
    result = []
    for name, code in parts:
        pieces: list[str] = []
        start = 0
        for left, right, ref in matches.get(name, []):
            pieces.extend((code[start:left], values[ref]))
            start = right
        result.append([name, "".join(pieces) + code[start:]])
    return result


def inline_images(
    space: Workspace, source: dict[str, Any], saved: dict[str, str] | None = None
) -> tuple[dict[str, Any], dict[str, bytes], list[dict[str, Any]]]:
    """仅替换完整字面量。绝不读取路径、网络资源、原始附件或别的会话。"""
    parts = source["parts"]
    matches = _find(parts)
    usages = [ref for group in matches.values() for _, _, ref in group]
    refs = list(dict.fromkeys(usages))
    if saved is not None and set(saved) != set(refs):
        raise DomainError(409, "程序引用与已核验的内联图片不一致。")
    if not refs:
        return source, {}, []
    if len(refs) > _MAX_IMAGES:
        reject("最多内联 4 张不同的本会话 PNG，相同图片可重复使用。")
    # 为 base64 和合成模块语句留出空间，避免超过现有程序封包上限。
    available = 320000 - len(encode(parts)) - 2048
    limit = min(_MAX_BYTES, available * 3 // 4) // len(refs)
    if limit < 512:
        reject("当前工程没有足够的图片空间，请精简模块或减少引用。")
    images, details = _images(space, refs, limit, saved)
    urls = {
        ref: "data:image/png;base64," + b64encode(data).decode("ascii")
        for ref, data in images.items()
    }
    if len(usages) == len(refs):
        direct = _rewrite(parts, matches, {ref: f"'{url}'" for ref, url in urls.items()})
        if all(len(code) <= 32000 for _, code in direct):
            return {**source, "parts": direct}, images, details
    # 大图分段、重复引用共用一份常量。生成的代码只包含固定语法、十六进制摘要与 base64。
    generated = []
    names = {name for name, _ in parts}
    values = {}
    for ref, url in urls.items():
        digest = ref[6:]
        var = "__png_" + digest
        if any(var in code for _, code in parts):
            reject("程序使用了内联图片的保留变量名，请重命名。")
        values[ref] = f"({var})"
        for i in range(0, len(url), 31800):
            name = f"png{digest[:16]}_{i // 31800}"
            if name in names:
                reject("请避免使用内联图片的保留模块名。")
            names.add(name)
            left = f"let {var}=" if i == 0 else f"{var}+="
            generated.append([name, left + "'" + url[i : i + 31800] + "';"])
    compiled = generated + _rewrite(parts, matches, values)
    if len(compiled) > 28 or len(encode(compiled)) > 320000:
        reject("图片分段后超出 28 段或 320000 字节，请减少模块或图片。")
    return {**source, "parts": compiled}, images, details
