"""离线程序封包。制品与源稿分别保留助手库，程序只能在无同源权限的子框架运行。"""

import base64
import hashlib
import html
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.media_decode import decode_image
from toolkits.studio_chat.workspace import encode, sha

_ASSETS = Path(__file__).with_name("assets")
_HELPERS = ("studio-botany.js", "studio-relief.js", "studio-environment.js", "studio.js")
_THREE_SHA = "9274bbcec8d96168626c732b5d31c775aa8cfb7eaa0599bec0c175908a2c1ce2"
HEAD = b'<!doctype html><html lang="zh-CN" data-studio="program">'
_MARK = b'<template id="source">'
_COVER = b'</template><template id="cover">'
_MAX_HTML = 24 * 1024 * 1024
_POLICY = (
    "default-src 'none'; base-uri 'none'; object-src 'none'; frame-src 'none'; "
    "form-action 'none'; connect-src 'none'; worker-src 'none'; script-src-attr 'none'; "
    "style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; font-src data:; "
)
_STYLE = (
    "html,body,#root,iframe{display:block;margin:0;width:100%;height:100%;border:0;"
    "overflow:hidden;background:#060c16}canvas{display:block}*{box-sizing:border-box}"
    "body{font-family:system-ui,sans-serif;color:white}"
)


@lru_cache(maxsize=1)
def _runtime() -> str:
    try:
        three = (_ASSETS / "three-r128.min.js").read_bytes()
        if sha(three) != _THREE_SHA:
            raise ValueError()
        license_text = (_ASSETS / "three-r128-LICENSE.txt").read_text("utf8")
        return "/*" + license_text + "*/\n" + three.decode()
    except (OSError, ValueError) as exc:
        raise DomainError(503, "三维运行库缺失或校验失败") from exc


def freeze_program(source: dict[str, Any]) -> dict[str, Any]:
    """定稿时同时冻结自有运行库。历史源稿和封包不从新版本套用场景逻辑。"""
    if "runtime" in source:
        return source
    try:
        # 依赖与入口一起冻结。重开旧作只使用其已有的 helper，避免装载新版改变画面。
        helper = "\n;\n".join((_ASSETS / name).read_text("utf8") for name in _HELPERS)
    except (OSError, UnicodeError) as exc:
        raise DomainError(503, "缺少程序作品运行库") from exc
    return {**source, "runtime": {"threeSha256": _THREE_SHA, "helper": helper}}


def source_lines(parts: list[list[str]]) -> tuple[str, list[tuple[int, str]]]:
    """记录拼接行号，定位跨段调用失败的模块。"""
    chunks = ["'use strict';\n"]
    line = 2
    offsets = []
    for name, code in parts:
        offsets.append((line, name))
        # 在多层 srcdoc 及 Windows 文本保存前统一换行，保持脚本摘要、行号不变。
        chunk = code.replace("\r\n", "\n").replace("\r", "\n") + "\n;\n"
        chunks.append(chunk)
        line += chunk.count("\n")
    return "".join(chunks), offsets


def _code(source: dict[str, Any]) -> tuple[str, str]:
    parts = source.get("parts")
    title = source.get("title")
    runtime = source.get("runtime")
    if (
        source.get("action") != "program"
        or not isinstance(title, str)
        or not title.strip()
        or len(title) > 90
        or not isinstance(parts, list)
        or not 1 <= len(parts) <= 28
        or not isinstance(runtime, dict)
        or runtime.get("threeSha256") != _THREE_SHA
    ):
        raise DomainError(409, "程序作品源稿或运行库不匹配")
    names = set()
    for part in parts:
        if (
            not isinstance(part, list)
            or len(part) != 2
            or not isinstance(part[0], str)
            or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,25}", part[0])
            or part[0] in names
            or not isinstance(part[1], str)
            or len(part[1]) > 32000
        ):
            raise DomainError(409, "程序模块格式无效")
        names.add(part[0])
    helper = runtime.get("helper")
    if (
        not isinstance(helper, str)
        or not helper
        or len(helper) > 128000
        or len(encode(parts)) > 320000
    ):
        raise DomainError(409, "程序内容或运行库超限")
    code, _ = source_lines(parts)
    if re.search(r"</?script\b|\x00", code + helper, re.I) or re.search(
        r"\b(?:https?|file|wss?)://", code, re.I
    ):
        raise DomainError(
            422, "仅提交离线纯 JS，删除 script 标签和外链。", "studio_tool_arguments_invalid"
        )
    # 单独的词法作用域绑定助手库所需挂载点，允许游戏自行声明同名 const root。
    bootstrap = (
        _runtime() + "\n;window.root = document.getElementById('root');\n"
        "window.Studio = (function(root) {\n" + helper + "\n;return Studio\n})(window.root);\n"
    )
    return bootstrap, "\n" + code


def _script_hash(text: str) -> str:
    # HTML 解析器在 CSP 校验前把 CR 和 CRLF 规整为 LF。
    content = text.replace("\r\n", "\n").replace("\r", "\n")
    return "'sha256-" + base64.b64encode(hashlib.sha256(content.encode()).digest()).decode() + "'"


def _cover(encoded: bytes | str) -> bytes:
    try:
        cover = base64.b64decode(encoded, validate=True)
        if not cover.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError()
        # 验证单帧 PNG 的尺寸、块、校验和与完整像素。
        decode_image(cover).close()
        return cover
    except (ValueError, TypeError) as exc:
        raise DomainError(409, "程序封面无法读取") from exc


def delivery_source(source: dict[str, Any], cover: bytes, expected: object) -> dict[str, Any]:
    """历史下载只读取正式源稿，需独立保留实测封面并复现已批准的 index.html。"""
    frozen = {**freeze_program(source), "coverPng": base64.b64encode(cover).decode("ascii")}
    if sha(pack(frozen)) != expected:
        raise DomainError(409, "程序源稿与已核验的离线页面不一致")
    return frozen


def pack(source: dict[str, Any], cover: bytes = b"") -> bytes:
    """确定性单文件 HTML。测试、预览与下载使用相同的两段脚本，宿主不执行模型源码。"""
    frozen = freeze_program(source)
    if "coverPng" in frozen:
        frozen = frozen.copy()
        saved = _cover(frozen.pop("coverPng"))
        if cover and cover != saved:
            raise DomainError(409, "不能替换已核验的程序封面")
        cover = saved
    bootstrap, code = _code(frozen)
    # srcdoc 还会继承外框策略，两边只允许同一组按字节核验的脚本，禁用内联事件。
    policy = _POLICY + f"script-src {_script_hash(bootstrap)} {_script_hash(code)}"
    head = (
        '<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="'
        + policy
        + '"><meta name="referrer" content="no-referrer"><meta http-equiv="x-dns-prefetch-control" content="off">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"><style>'
        + _STYLE
        + "</style>"
    )
    inner = (
        "<!doctype html>"
        + head
        + '<div id="root"></div><script>'
        + bootstrap
        + "</script>\n<script>"
        + code
        + "</script>"
    )
    page = (
        head + "<title>" + html.escape(frozen["title"]) + "</title><body>"
        '<iframe title="交互作品" sandbox="allow-scripts" allow="fullscreen" autofocus referrerpolicy="no-referrer" srcdoc="'
        + html.escape(inner, quote=True)
        + '"></iframe>'
    )
    data = (
        HEAD
        + page.encode()
        + _MARK
        + base64.b64encode(encode(frozen))
        + _COVER
        + base64.b64encode(cover)
        + b"</template></body></html>"
    )
    if len(data) > _MAX_HTML:
        raise DomainError(413, "程序作品过大，请缩小画幅")
    return data


def unpack(page: bytes) -> tuple[dict[str, Any], bytes]:
    """只对已鉴权、校验摘要的制品重开，外层标记和子框架权限必须逐字节匹配。"""
    try:
        if not page.startswith(HEAD) or len(page) > _MAX_HTML:
            raise ValueError()
        raw, rest = page.split(_MARK, 1)[1].split(_COVER, 1)
        if len(raw) > 2_000_000:
            raise ValueError()
        cover = _cover(rest.split(b"</template>", 1)[0])
        source = json.loads(base64.b64decode(raw, validate=True))
        if not isinstance(source, dict) or "runtime" not in source or page != pack(source, cover):
            raise ValueError()
        return source, cover
    except (ValueError, TypeError, IndexError, KeyError, RecursionError) as exc:
        raise DomainError(409, "程序包摘要或运行库不匹配") from exc
