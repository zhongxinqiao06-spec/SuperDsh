"""对话作品的媒体白名单。输出、预览与源稿分别鉴权，禁止把任意网页作为预览。"""

import json
from base64 import b64decode
from io import BytesIO
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile
from zlib import error as ZlibError

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.workspace import Workspace, sha

FORMATS = {
    "image": ("image", "image/png"),
    "scene": ("image", "image/png"),
    "video": ("video", "video/mp4"),
    "interaction": ("interaction", "application/zip"),
}
# HTML 只作为纯文本返回。调用方以不继承本站来源的 sandbox srcdoc 展示。
VIEW_TYPE = "text/plain"


def output_format(candidate: dict) -> tuple[str, str]:
    """旧图片版本没有 kind，继续按原 PNG 契约读取。"""
    kind = candidate.get("kind", "image")
    if kind not in FORMATS:
        raise DomainError(409, "作品类型不可用")
    return FORMATS[kind]


def interaction_page(archive: bytes, role: str = "page") -> tuple[bytes, str]:
    """仅从本系统封存的交付包内存读取固定成员，检查模板、内容和大小。"""
    from toolkits.studio_chat.interaction import check_interaction
    from toolkits.studio_chat.interaction_template import DATA_CLOSE, DATA_OPEN
    from toolkits.studio_chat.program_pack import HEAD, unpack

    if role not in ("page", "viewer", "cover", "video"):
        raise DomainError(404, "该作品没有指定媒体")
    try:
        with ZipFile(BytesIO(archive)) as package:
            item = package.getinfo("index.html")
            if (
                package.namelist() != ["index.html"]
                or item.file_size > 48 * 1024 * 1024
                or item.compress_type not in (ZIP_DEFLATED, ZIP_STORED)
                or item.flag_bits & 1
            ):
                raise ValueError()
            html = package.read(item)
        if html.startswith(HEAD):
            _, cover = unpack(html)
            if role == "cover":
                return cover, "image/png"
            if role == "video":
                raise DomainError(404, "该程序没有短片")
            return html, VIEW_TYPE
        if not check_interaction(html).get("passed"):
            raise ValueError()
        if role in ("cover", "video"):
            config = json.loads(html.split(DATA_OPEN, 1)[1].split(DATA_CLOSE, 1)[0])
            if role == "video":
                if not config.get("movie"):
                    raise DomainError(404, "该版本没有短片")
                return b64decode(
                    config["movie"]["src"].split(",", 1)[1], validate=True
                ), "video/mp4"
            return b64decode(config["views"][0]["src"].split(",", 1)[1], validate=True), "image/png"
        return html, VIEW_TYPE
    except (
        BadZipFile,
        ZlibError,
        EOFError,
        RuntimeError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        RecursionError,
    ) as exc:
        raise DomainError(409, "漫游包未通过检查") from exc


def scene_page(source: dict) -> tuple[bytes, str]:
    """机位场景重建固定模板。程序源稿重建受限内层沙箱，外层始终作为纯文本传输。"""
    from toolkits.studio_chat.world_webgl import celestial_viewer, embedded_viewer

    try:
        if source["action"] == "program":
            from toolkits.studio_chat.program_pack import pack

            return pack(source), VIEW_TYPE
        if source["action"] == "interaction":
            views = source["views"]
            spec = {**source["scene"], "camera": views[0]["camera"]}
            return embedded_viewer(source["title"], spec, views), VIEW_TYPE
        if source["action"] == "scene":
            if source.get("profile") == "celestial-still":
                # 迁入的静态作品只接受工程数据，始终从固定着色器重建，禁止导入任意网页。
                return celestial_viewer(
                    source["title"], source["spec"], source["views"], source["plan"]
                ), VIEW_TYPE
            return embedded_viewer("三维预览", source["spec"], []), VIEW_TYPE
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise DomainError(409, "场景无法编译，请检查工程") from exc
    raise DomainError(404, "没有三维源稿")


def derived_media(kind: str, role: str, data: bytes) -> tuple[bytes, str]:
    """只从已核对正式文件派生预览。历史版本与工作区留存解耦。"""
    if role == "viewer" and kind in ("scene", "interaction"):
        try:
            source = json.loads(data)
        except (ValueError, RecursionError) as exc:
            raise DomainError(409, "作品源稿读取失败") from exc
        actions = ("scene",) if kind == "scene" else ("interaction", "program")
        if not isinstance(source, dict) or source.get("action") not in actions:
            raise DomainError(409, "作品类型与源稿不匹配")
        return scene_page(source)
    if role == "cover" and kind in ("image", "scene"):
        return data, "image/png"
    if kind == "interaction" and role in ("cover", "page", "video"):
        return interaction_page(data, role)
    if role == "cover" and kind == "video":
        from toolkits.studio_chat.video import sample_video

        with TemporaryDirectory() as tmp:
            return sample_video(data, 0, tmp), "image/png"
    raise DomainError(404, "该作品没有指定媒体")


def candidate_media(space: Workspace, candidate: dict, role: str) -> tuple[bytes, str]:
    """根据受管收据定位同一工作区的派生物，不接受客户端传入文件名。"""
    ref = candidate["ref"]
    kind = candidate.get("kind", "image")
    record = space.get(ref, ref.split("_", 1)[0])
    if role == "cover":
        parent = candidate.get("parentRef") if kind in ("video", "interaction") else ref
        if not isinstance(parent, str):
            raise DomainError(409, "候选缺少源画面")
        if kind == "interaction" and "program" in record:
            # 只读该轮实测首帧，避免为每张列表缩略图重复打包完整 HTML。
            receipt = record.get("report")
            if (
                not isinstance(receipt, dict)
                or receipt.get("parentRef") != parent
                or receipt.get("sha256") != candidate.get("sha256")
                or receipt.get("browserTested") is not True
                or receipt.get("passed") is not True
            ):
                raise DomainError(409, "程序封面与试玩记录不匹配")
            frame = space.get(parent, "image")
            if frame.get("action") != "capture" or frame.get("projectRef") != record["program"]:
                raise DomainError(409, "程序封面不是本轮实测截图")
        return space.preview(parent), "image/png"
    if kind == "scene" and role == "viewer":
        return scene_page({"action": "scene", "spec": record["source"]})
    if kind == "video" and role == "video":
        data = space.read(str(record["mp4"]))
        if sha(data) == candidate["sha256"]:
            return data, "video/mp4"
    if kind == "interaction" and role in ("page", "viewer", "video"):
        from toolkits.studio_chat.interaction_candidate import preview_interaction

        data, source = preview_interaction(space, ref, candidate["sha256"])
        if source["action"] == "program":
            return interaction_page(data, role)
        return scene_page(source) if role == "viewer" else interaction_page(data, role)
    raise DomainError(404, "该候选没有指定媒体")
