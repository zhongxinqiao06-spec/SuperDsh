"""显式执行的真实 Flash + 原生 DSH 路由验收。使用临时库，凭据只由启动方注入内存。"""

import asyncio
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import bootstrap, grant_studio_points
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text
from studio_director_live import login_creator
from test_chat_creation import BASE, configure


@pytest.fixture
def platform_settings() -> dict[str, object]:
    """只注入开发平台已经批准的当前模型来源。"""
    return {"provider_allowed_origins": os.environ["STUDIO_ALLOWED_ORIGINS"]}


@pytest.fixture(scope="session")
def live_settings() -> tuple[str, str, str]:
    """子进程启动之前清除注入值，不从用户目录读取配置。"""
    model = os.environ.pop("STUDIO_CHAT_MODEL")
    return os.environ.pop("STUDIO_BASE_URL"), model, os.environ.pop("STUDIO_API_KEY")


async def receipts(app: FastAPI, sid: str) -> list[dict]:
    async with app.state.database.sessions() as session:
        rows = await session.execute(
            text(
                "select state,result,tool_id from web_tool_executions where session_id=:sid order by created_at"
            ),
            {"sid": sid},
        )
        return [dict(row) for row in rows.mappings()]


async def turn(
    app: FastAPI, client: AsyncClient, sid: str, prompt: str, start: int
) -> tuple[str, bytes]:
    """通过正式消息入口运行，必须取得真实工具收据，不能以模型声称的图片链接验收。"""
    sent = await client.post(
        f"/api/sessions/{sid}/runtime/messages",
        json={
            "text": prompt,
            "clientMessageId": uuid4().hex,
        },
    )
    assert sent.status_code == 200, sent.text[:280]
    print("已受理", flush=True)
    last = ""
    async with asyncio.timeout(240):
        while True:
            await asyncio.sleep(1)
            snapshot = (await client.get(f"/api/sessions/{sid}/snapshot")).json()
            status = snapshot.get("session", {}).get("status")
            rows = (await receipts(app, sid))[start:]
            stages = [r["state"] for r in rows]
            state = str((status, stages))
            if state != last:
                last = state
                print(state, flush=True)
            if status == "error" or status == "idle" and snapshot.get("timeline", {}).get("items"):
                break
    items = snapshot.get("timeline", {}).get("items", [])
    if not rows or status == "error":
        print(
            "timeline",
            [(x.get("type"), x.get("role"), str(x.get("content", ""))[:160]) for x in items[-4:]],
            flush=True,
        )
    assert status == "idle" and rows
    detail = await client.get(f"{BASE}/threads/{sid}")
    assert detail.status_code == 200, detail.text[:120]
    eligible = {c["ref"] for c in detail.json()["candidates"]}
    print(
        "候选数",
        len(eligible),
        "消息类型",
        [(i.get("type"), i.get("role")) for i in items[-5:]],
        flush=True,
    )
    for r in reversed(rows):
        data = r["result"] or {}
        content = data.get("structuredContent", data)
        ref = content.get("ref", "")
        if (
            r["state"] == "completed"
            and ref in eligible
            and content.get("candidate") is True
            and "sha256" in content
            and "passed" not in content
        ):
            url = f"{BASE}/threads/{sid}/candidates/{ref}/preview"
            image = await client.get(url)
            assert image.status_code == 200, image.status_code
            assert (
                image.headers["content-type"] == "image/png"
                and "no-store" in image.headers["cache-control"]
            )
            assert image.content.startswith(b"\x89PNG")
            assert hashlib.sha256(image.content).hexdigest() == content["sha256"]
            return ref, image.content
    pytest.fail("未找到可核对的绘图回执 " + str([list((r["result"] or {}).keys()) for r in rows]))


async def test_flash_session(
    live_settings: tuple[str, str, str], platform: tuple[FastAPI, AsyncClient]
) -> None:
    app, client = platform
    out = Path(os.environ["WEB_ADMIN_VALIDATION_DIR"])
    await bootstrap(client)
    await configure(app, *live_settings)
    services = app.state.services
    admin = client.headers["Authorization"]
    await login_creator(client)
    token = client.headers["Authorization"]
    account = await services.identity.authenticate(token.removeprefix("Bearer "))
    target = await services.studio_chat.models.check_configuration(account)
    assert target.model_id == live_settings[1]
    client.headers["Authorization"] = admin
    await grant_studio_points(client, account.user_id, 2000)
    client.headers["Authorization"] = token
    response = await client.post(BASE + "/threads", json={"requestKey": "native-live"})
    assert response.status_code == 200, response.text[:250]
    sid = response.json()["sessionId"]
    purpose = (await services.conversations.own(account, sid)).source["purpose"]
    assert purpose == target.purpose(services.studio_chat.package_id)
    url = f"{BASE}/threads/{sid}/runtime"
    started = await client.post(url + "/prepare")
    assert started.is_success, started.text[:240]
    async with asyncio.timeout(105):
        while True:
            result = await client.get(url)
            assert result.is_success, result.text[:240]
            agent = result.json()["agent"]
            assert agent["status"] != "error", agent.get("error")
            if agent["status"] == "running":
                break
            await asyncio.sleep(1)
    print("原生执行端已就绪", flush=True)
    models = services.studio_chat.models
    selected = await models.select(account, purpose=purpose)
    blocked = await client.post(
        f"/api/sessions/{sid}/runtime/messages",
        json={
            "text": "试图指定其他模型",
            "clientMessageId": uuid4().hex,
            "selections": {"model": "not-authorized"},
        },
    )
    assert blocked.status_code == 409
    assert not await receipts(app, sid)
    prompt = "请设计一张 720×480 的极简旅行海报，主题是月夜的山湖和远处亮灯的小屋。自主构图和配色，不用文字。请实际调用工作稿和绘图工具生成一张可预览图片，复核后停下，只试稿，不交付。"
    first, image = await turn(app, client, sid, prompt, 0)
    (out / "draft.png").write_bytes(image)
    assert await models.require_current(account, sid, purpose=purpose) == selected
    rows = await receipts(app, sid)
    binding = await services.agent_execution.binding.frozen(account, sid)
    mapping = {t["id"]: t.get("logicalId") for t in binding.snapshots}
    assert len(mapping) == len(services.studio_chat.tools.allowed)
    visible = await services.studio_chat.tools.preset_for(account, binding)
    assert {
        t["logicalId"] for t in visible.snapshots if t["kind"] == "tool"
    } == services.studio_chat.tools.allowed_operations
    assert sum(t["kind"] == "skill" for t in visible.snapshots) == 7
    print("首稿", [mapping[r["tool_id"]] for r in rows], flush=True)
    second, update = await turn(
        app,
        client,
        sid,
        "继续修改上张图，把月亮换成暖金色，保留原构图与其他图层。请使用局部修订工具生成新的预览并复核，仍不交付。",
        len(rows),
    )
    assert first != second and image != update
    (out / "revision.png").write_bytes(update)
    assert await models.require_current(account, sid, purpose=purpose) == selected
    original = await client.get(f"{BASE}/threads/{sid}/candidates/{first}/preview")
    assert original.content == image
    client.headers["Authorization"] = admin
    foreign = await client.get(f"{BASE}/threads/{sid}/candidates/{first}/preview")
    assert foreign.status_code == 404
    client.headers["Authorization"] = token
    calls = [(mapping[r["tool_id"]], r["state"]) for r in await receipts(app, sid)]
    await services.agent_execution.assert_binding_idle(account, sid)
    assert all(state in {"completed", "rejected"} for _, state in calls)
    assert {
        "studio_chat_draft",
        "studio_chat_draw",
        "studio_chat_review",
        "studio_chat_repair",
    } <= {k for k, state in calls if state == "completed"}
    print("收据", calls, flush=True)
    # 同一主线先选旧稿再保存局改，防止服务端总取最后一张而忽略用户选择。
    thread = f"{BASE}/threads/{sid}"
    for revision, (ref, content) in enumerate(((first, image), (second, update))):
        plan = await client.post(
            thread + "/deliveries",
            json={
                "title": "月夜山湖",
                "ref": ref,
                "requestKey": uuid4().hex,
                "revision": revision,
            },
        )
        assert plan.status_code == 200, plan.text[:220]
        pending = plan.json()
        saved = await client.post(
            thread + "/deliveries/" + pending["id"] + "/confirm",
            json={"planHash": pending["planHash"]},
        )
        assert saved.status_code == 200, saved.text[:220]
        item = saved.json()
        path = BASE + "/works/" + item["workId"]
        assert len((await client.get(path)).json()["versions"]) == revision + 1
        prefix = path + "/versions/" + item["id"]
        assert (await client.get(prefix + "/image")).content == content
        source = await client.get(prefix + "/source")
        assert source.status_code == 200 and source.json().get("action")
        listing = (await client.get("/api/studio/works?mode=chat&focusId=" + item["workId"])).json()
        assert listing["focusFound"] and listing["items"][0]["version"] == revision + 1
        print("已核验图片、源稿与作品目录版本", revision + 1, flush=True)
    (out / "flash-receipts.json").write_text(
        json.dumps(
            {
                "model": target.model_id,
                "selectionVerified": True,
                "tools": calls,
                "imageSha256": [hashlib.sha256(b).hexdigest() for b in (image, update)],
            },
            indent=2,
        ),
        "utf-8",
    )
