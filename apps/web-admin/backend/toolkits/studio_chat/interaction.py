"""把授权的真实机位与可选短片封装成单文件离线作品，不执行输入或外部资源。"""

import json
import re
from base64 import b64decode, b64encode
from collections.abc import Iterator
from hashlib import sha256
from typing import cast

from toolkits.studio_chat.interaction_geometry import compile_scene
from toolkits.studio_chat.interaction_template import DATA_CLOSE, DATA_OPEN, page
from toolkits.studio_chat.media_decode import MAX_BYTES, decode_image

_MAX_HTML = 48 * 1024 * 1024
_MAX_MEDIA = 35 * 1024 * 1024
_PNG = "data:image/png;base64,"
_MP4 = "data:video/mp4;base64,"


def _label(value: object, maximum: int) -> str:
    """纯文字标签，不容许 HTML、事件属性、URL 协议或不可见控制符。"""
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= maximum
        or not value.isprintable()
        or not value.strip()
        or re.search(
            r"[<>]|(?:javascript|vbscript|data|https?|file)\s*:|\bon[a-z]+\s*=", value, re.I
        )
    ):
        raise ValueError("请提供简短的单行纯文字标题和机位名")
    return value.strip()


def _boxes(data: bytes) -> Iterator[tuple[bytes, bytes]]:
    """只接受本地编码器所使用的普通 MP4 盒，所有切片限定在当前父盒范围内。"""
    offset = 0
    for _ in range(512):
        if offset == len(data):
            return
        size = int.from_bytes(data[offset : offset + 4], "big")
        if size < 8 or offset + size > len(data):
            raise ValueError("视频结构截断或编码格式不受支持")
        yield data[offset + 4 : offset + 8], data[offset + 8 : offset + size]
        offset += size
    raise ValueError("视频结构过于复杂")


def _box(data: bytes, name: bytes) -> bytes:
    matched = [value for key, value in _boxes(data) if key == name]
    if len(matched) != 1:
        raise ValueError("视频缺少唯一的必要轨道信息")
    return matched[0]


def _movie_info(data: bytes) -> dict[str, object]:
    """静态验证 AVC 视频及可选 AAC 声轨；完整逐帧审计由视频工具单独完成。"""
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES or data[4:8] != b"ftyp":
        raise ValueError("请提供有效的本地 MP4 成品")
    if not _box(data, b"mdat"):
        raise ValueError("视频缺少实际帧数据")
    tracks = [track for name, track in _boxes(_box(data, b"moov")) if name == b"trak"]
    kinds = set()
    for track in tracks:
        media = _box(track, b"mdia")
        kind = _box(media, b"hdlr")[8:12]
        if kind not in (b"vide", b"soun") or kind in kinds:
            raise ValueError("视听轨道不能重复或含外部数据")
        kinds.add(kind)
        table = _box(_box(media, b"minf"), b"stbl")
        description = _box(table, b"stsd")
        if description[12:16] != (b"avc1" if kind == b"vide" else b"mp4a"):
            raise ValueError("请使用 H.264 MP4 和可选 AAC 音轨")
        if not int.from_bytes(_box(table, b"stsz")[8:12], "big"):
            raise ValueError("视听轨道为空")
    if b"vide" not in kinds:
        raise ValueError("视频没有画面轨道")
    return {"audio": b"soun" in kinds, "sha256": sha256(data).hexdigest()}


def _encoded(content: bytes, prefix: str) -> str:
    return prefix + b64encode(content).decode("ascii")


def _unpack(value: object, prefix: str) -> bytes:
    if not isinstance(value, str) or not value.startswith(prefix):
        raise ValueError("只接受内嵌媒体")
    if len(value) > len(prefix) + (MAX_BYTES + 2) // 3 * 4:
        raise ValueError("嵌入媒体超限")
    return b64decode(value[len(prefix) :], validate=True)


def _prepare(
    title: str, views: list[tuple[str, bytes]], movie: bytes | None, scene: dict[str, object] | None
) -> tuple[bytes, dict[str, object]]:
    title = _label(title, 90)
    if not isinstance(views, list) or not 2 <= len(views) <= 12:
        raise ValueError("离线交互作品需要 2 至 12 个有效机位")
    assets = []
    names: list[str] = []
    pixels: set[bytes] = set()
    shape = None
    total = 0
    for pair in views:
        if not isinstance(pair, tuple) or len(pair) != 2:
            raise ValueError("每个机位须提供名称与 PNG 字节")
        name = _label(pair[0], 40)
        png = pair[1]
        if not isinstance(png, bytes) or not png.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("机位仅接受静态 PNG")
        total += len(png)
        if total > _MAX_MEDIA:
            raise ValueError("机位资源总量超限")
        with decode_image(png, max_side=4096, max_pixels=4_194_304) as image:
            if shape is not None and shape != image.size:
                raise ValueError("对照机位需要相同的画面尺寸")
            if image.getbbox() is None:
                raise ValueError("机位没有可见像素")
            shape = image.size
            digest = sha256(image.tobytes()).digest()
        if name in names or digest in pixels:
            raise ValueError("机位名称和画面均需互不相同")
        names.append(name)
        pixels.add(digest)
        assets.append({"name": name, "src": _encoded(png, _PNG), "sha256": sha256(png).hexdigest()})
    video = None
    if movie is not None:
        info = _movie_info(movie)
        if total + len(movie) > _MAX_MEDIA:
            raise ValueError("机位和视频总量超过 35 MiB，请降低画幅或缩短视频")
        video = {**info, "src": _encoded(movie, _MP4)}
    config: dict[str, object] = {"title": title, "views": assets, "movie": video}
    world = compile_scene(scene, shape) if scene is not None else None
    if world:
        config["world"] = world
    payload = (
        json.dumps(
            config,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        .replace("<", "\\u003c")
        .encode("utf-8")
    )
    band = scene is not None and any(
        isinstance(m.get("surface"), dict) and m["surface"]["kind"] == "band"
        for m in cast(list[dict], scene["materials"])
    )
    result = page(title, payload, roam=world is not None, band=band)
    if len(result) > _MAX_HTML:
        raise ValueError("交互作品体积超限")
    return result, {
        "title": title,
        "views": len(names),
        "viewNames": names,
        "viewSha256": [asset["sha256"] for asset in assets],
        "width": shape[0] if shape else 0,
        "height": shape[1] if shape else 0,
        "hasVideo": video is not None,
        "hasRoam": world is not None,
        "triangles": world["triangles"] if world else 0,
        "hasAudio": bool(video and video["audio"]),
        "videoSha256": video["sha256"] if video else None,
    }


def build_interaction(
    title: str,
    views: list[tuple[str, bytes]],
    movie: bytes | None = None,
    *,
    scene: dict[str, object] | None = None,
) -> bytes:
    """生成可离线打开的 HTML。调用方负责校验同源工程和各机位的实际投影。"""
    return _prepare(title, views, movie, scene)[0]


def check_interaction(data: bytes) -> dict[str, object]:
    """静态检查数据、媒体及固定模板。逐字节重建以拒绝额外脚本，不声称已实测浏览器。"""
    result: dict[str, object] = {"passed": False, "browserTested": False}
    if not isinstance(data, bytes) or not 0 < len(data) <= _MAX_HTML:
        return {**result, "issues": ["invalid_size"]}
    result["sha256"] = sha256(data).hexdigest()
    start = data.find(DATA_OPEN)
    end = data.find(DATA_CLOSE, start + len(DATA_OPEN))
    if start < 0 or end < 0:
        return {**result, "issues": ["missing_payload"]}
    try:
        config = json.loads(data[start + len(DATA_OPEN) : end])
        if not isinstance(config, dict) or not isinstance(config.get("views"), list):
            raise ValueError("无效作品数据")
        if not 2 <= len(config["views"]) <= 12:
            raise ValueError("机位数量错误")
        views = [
            (row["name"], _unpack(row["src"], _PNG))
            for row in config["views"]
            if isinstance(row, dict)
        ]
        movie = _unpack(config["movie"]["src"], _MP4) if config["movie"] is not None else None
        world = config.get("world")
        scene = world["source"] if isinstance(world, dict) else None
        canonical, evidence = _prepare(cast(str, config["title"]), views, movie, scene)
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        return {**result, "issues": ["invalid_payload"]}
    if data != canonical:
        return {**result, "issues": ["template_or_asset_mismatch"]}
    return {**result, **evidence, "passed": True, "issues": []}
