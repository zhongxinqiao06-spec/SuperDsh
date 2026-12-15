"""真实浏览器的离线封包、双层沙箱与正式制品回读回归。"""

import html
import json
import os
from io import BytesIO
from pathlib import Path
from typing import Any, cast
from zipfile import ZipFile

import pytest
from PIL import Image
from playwright.sync_api import sync_playwright

from app.infrastructure.errors import DomainError
from app.modules.studio.service.chat_media import (
    VIEW_TYPE,
    candidate_media,
    derived_media,
    interaction_page,
)
from app.modules.studio.service.chat_render_service import _render_recipe
from toolkits.studio_chat import program_candidate, program_pack
from toolkits.studio_chat.delivery import delivery
from toolkits.studio_chat.interaction import build_interaction
from toolkits.studio_chat.interaction_candidate import _zip, audit_interaction
from toolkits.studio_chat.program_pack import freeze_program, pack, unpack
from toolkits.studio_chat.program_probe import _chrome
from toolkits.studio_chat.workspace import Workspace, encode, sha


def _source() -> dict[str, Any]:
    return {
        "title": "雪地 & </title><script>throw 1</script>",
        "action": "program",
        "parts": [
            ["stage", "const root = document.createElement('div');\r\nconst app = Studio.stage()"],
            [
                "check",
                """
const node = document.getElementById('root')
node.dataset.renderer = THREE.REVISION
try { window.parent.document.title = 'escape' } catch { node.dataset.opaque = 'yes' }
addEventListener('securitypolicyviolation', e => { node.dataset.blocked = e.effectiveDirective })
addEventListener('keydown', e => { node.dataset.key = e.code })
fetch('/forbidden').catch(() => {})
""",
            ],
        ],
    }


def test_browser_program_offline_file_and_preview(tmp_path: Path) -> None:
    """直接双击与嵌入预览都能运行，模型的根节点变量、HTML 标记不污染外层。"""
    if getattr(os, "geteuid", lambda: 1)() == 0:
        pytest.skip("Chromium 需要非 root 沙箱运行环境")
    try:
        chrome = _chrome()
    except DomainError:
        pytest.skip("需要系统 Chromium")
    data = pack(_source())
    errors: list[str] = []
    with sync_playwright() as engine:
        browser = engine.chromium.launch(
            executable_path=chrome,
            headless=True,
            chromium_sandbox=True,
            args=[
                "--disable-background-networking",
                "--disable-extensions",
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
            ],
            env={
                k: v
                for k, v in os.environ.items()
                if k.upper()
                in {
                    "SYSTEMROOT",
                    "WINDIR",
                    "TMP",
                    "TEMP",
                    "PATH",
                    "LANG",
                    "LD_LIBRARY_PATH",
                    "TMPDIR",
                }
            },
        )
        context = browser.new_context(offline=True, service_workers="block", accept_downloads=False)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)[:180]))
        for nested in (False, True):
            file = tmp_path / f"{nested}.html"
            if nested:
                file.write_text(
                    '<meta charset="utf-8"><iframe sandbox="allow-scripts" srcdoc="'
                    + html.escape(data.decode(), quote=True)
                    + '"></iframe>',
                    encoding="utf8",
                )
            else:
                file.write_bytes(data)
            page.goto(file.as_uri())
            assert len(page.frames) == 2 + nested
            app = page.frames[-1]
            assert not errors
            app.wait_for_selector('#root[data-blocked="connect-src"] canvas', timeout=6000)
            node = app.locator("#root")
            assert node.get_attribute("data-opaque") == "yes"
            assert node.get_attribute("data-renderer") == "128"
            node.click()
            page.keyboard.press("w")
            assert node.get_attribute("data-key") == "KeyW"
            assert not errors
        browser.close()


def _png(value: int = 0) -> bytes:
    data = BytesIO()
    with Image.new("RGB", (16, 9), (value, 30, 80)) as layer:
        layer.save(data, "PNG")
    return data.getvalue()


def test_existing_view_archives_remain_separate_from_programs() -> None:
    cover = _png()
    page = build_interaction("机位漫游", [("正面", cover), ("背面", _png(24))])
    archive = _zip(page)
    assert derived_media("interaction", "page", archive) == (page, VIEW_TYPE)
    assert derived_media("interaction", "cover", archive) == (cover, "image/png")
    with pytest.raises(DomainError) as exc:
        derived_media("interaction", "video", archive)
    assert exc.value.status == 404


@pytest.mark.parametrize(
    "code",
    [
        "x = '</ScRiPt>'",
        "x = 'https://studio.invalid/app.js'",
        "x = 'wss://offline.invalid/'",
        "x = 'file:///not-allowed'",
        "x = '<script type=module>'",
        "x = '\0'",
    ],
)
def test_untrusted_modules_reject_markup_or_external_dependencies(code: str) -> None:
    with pytest.raises(DomainError) as exc:
        pack({**_source(), "parts": [["bad", code]]})
    assert exc.value.status == 422


def test_authenticated_program_requires_original_sandbox_and_valid_cover() -> None:
    source, cover = freeze_program(_source()), _png()
    page = pack(source, cover)
    assert unpack(page) == (source, cover)
    assert b"The MIT License" in page and b"2010-2021 three.js authors" in page
    assert b"<script>throw 1</script>" not in page
    for invalid in (
        page.replace(b' sandbox="allow-scripts"', b"", 1),
        page.replace(b"connect-src", b"other-src", 1),
        page + b"x",
        pack(source, cover[:16]),
    ):
        with pytest.raises(DomainError) as exc:
            interaction_page(_zip(invalid))
        assert exc.value.status == 409
    for invalid_source in (
        b"[]",
        b"invalid",
        encode({**source, "runtime": {"threeSha256": "0" * 64}}),
        encode({**source, "parts": [["invalid/name", "code"]]}),
    ):
        with pytest.raises(DomainError) as exc:
            derived_media("interaction", "viewer", invalid_source)
        assert exc.value.status == 409
    with pytest.raises(DomainError):
        derived_media("scene", "viewer", encode(source))
    extra = BytesIO()
    with ZipFile(extra, "w") as archive:
        archive.writestr("index.html", page)
        archive.writestr("other.js", "")
    with pytest.raises(DomainError):
        interaction_page(extra.getvalue())


def test_delivery_matches_approved_page_after_workspace_and_helper_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """用固定的探针回执单独验证审批、制品、历史读回与拒绝误用机位渲染。"""
    space = Workspace(tmp_path, "a" * 64)
    draft = space.put("draft", {"title": "测试", "width": 400, "height": 225})
    project = space.put("program", {"draftRef": draft, "parts": [["main", "const a=1"]]})
    cover = _png()
    probe = {"browserTested": True, "issues": [], "samples": [{}, {}]}
    monkeypatch.setattr(program_candidate, "probe", lambda *_: (probe, [cover, _png(1)]))
    result = program_candidate.playtest(
        space, project, [{"key": "w", "expect": "speed", "ms": 120}]
    )
    ref = result["ref"]
    candidate = {"kind": "interaction", **result}
    assert candidate_media(space, candidate, "cover") == (cover, "image/png")
    page, mime = candidate_media(space, candidate, "page")
    assert mime == VIEW_TYPE and sha(page) == result["htmlSha256"]
    assert candidate_media(space, candidate, "viewer") == (page, VIEW_TYPE)
    for bad in ({"parentRef": result["screenshots"][1]}, {"sha256": "0" * 64}):
        with pytest.raises(DomainError):
            candidate_media(space, {**candidate, **bad}, "cover")
    with pytest.raises(DomainError):
        candidate_media(space, {**candidate, "sha256": "0" * 64}, "page")
    with pytest.raises(DomainError) as exc:
        _render_recipe(space, candidate, 4, 10)
    assert exc.value.status == 422

    audit = audit_interaction(space, ref, str(tmp_path))
    plan = delivery(space, "prepare", None, ref, *audit)
    with pytest.raises(DomainError):
        delivery(space, "execute", "stale", ref, *audit)
    with pytest.raises(DomainError):
        delivery(
            space,
            "prepare",
            None,
            ref,
            audit[0],
            audit[1],
            audit[2],
            {**audit[3], "browserTested": False},
        )
    with pytest.raises(DomainError):
        delivery(
            space, "prepare", None, ref, audit[0], audit[1], {**audit[2], "title": "更改"}, audit[3]
        )
    saved = delivery(space, "execute", plan["planHash"], ref, *audit)
    files = cast(list[dict], saved["_pendingArtifacts"])
    assert [f["metadata"]["role"] for f in files] == ["interaction", "source"]
    archive, document = [(tmp_path / f["objectKey"]).read_bytes() for f in files]
    assert sha(archive) == result["sha256"]
    assert sha(document) == cast(dict, plan["plan"])["sourceSha256"]
    assert json.loads(document)["parts"] == [["main", "const a=1"]]
    # 模拟旧工作区已释放，新版本也不再提供旧助手库。下载内容仍与已批准单文件逐字节一致。
    monkeypatch.setattr(program_pack, "_ASSETS", tmp_path)
    monkeypatch.setattr(Workspace, "get", lambda *_: pytest.fail("已交付版本不能读取临时工作区"))
    assert derived_media("interaction", "viewer", document) == (page, VIEW_TYPE)
    assert derived_media("interaction", "page", archive) == (page, VIEW_TYPE)
    assert derived_media("interaction", "cover", archive) == (cover, "image/png")
    with pytest.raises(DomainError) as exc:
        derived_media("interaction", "video", archive)
    assert exc.value.status == 404
