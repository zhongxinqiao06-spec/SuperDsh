"""同一常驻 DSH 中验证管理员改动抵达真实出站请求，只在供应商 HTTP 边界使用合成回复。"""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from conftest import bootstrap, grant_studio_points
from fastapi import FastAPI
from studio_director_live import login_creator
from test_chat_management import (
    ALTERNATE,
    BASE,
    FLASH,
    PRODUCT,
    _capability,
    _default,
    _edit_model,
    _id,
    _initialize,
    _model,
    _save_agent,
    _thread,
)

from app.modules.models.service.provider_transport import ProviderTransport
from fixtures.device_connector import loopback_application
from fixtures.dsh_models import ControlledModels


async def _send(client: httpx.AsyncClient, sid: str, *, prepare: bool = False) -> None:
    """首次准备后连续提交，通过真实会话 HTTP 接口观察运行状态。"""
    if prepare:
        url = f"{BASE}/threads/{sid}/runtime"
        response = await client.post(url + "/prepare")
        assert response.is_success, response.text
        async with asyncio.timeout(105):
            while True:
                status = await client.get(url)
                assert status.is_success, status.text
                agent = status.json()["agent"]
                assert agent["status"] != "error", agent.get("error")
                if agent["status"] == "running":
                    break
                await asyncio.sleep(0.25)
    result = await client.post(
        f"/api/sessions/{sid}/runtime/messages",
        json={"text": "请用一句话介绍支持的创作方式。", "clientMessageId": uuid4().hex},
    )
    assert result.is_success, result.text
    async with asyncio.timeout(35):
        while True:
            snapshot = (await client.get(f"/api/sessions/{sid}/snapshot")).json()
            status = snapshot["session"]["status"]
            assert status != "error"
            if status == "idle" and snapshot.get("timeline", {}).get("items"):
                return
            await asyncio.sleep(0.2)


async def test_hot_defaults_reach_same_native_host(
    platform: tuple[FastAPI, httpx.AsyncClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    """先启动执行端，再新增模型和下发预置。不可依赖定时刷新或重启。"""
    app, _ = platform
    services = app.state.services
    calls: list[tuple[str, bool, bool, bool]] = []
    model = ControlledModels()
    first, second = "验证标记甲云海", "验证标记乙星河"

    def receive(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        prompt = json.dumps(body["messages"], ensure_ascii=False)
        # DSH 还会独立请求短标题。仅核对装配了工具的创作轮，标题不得继承创作参数。
        if body.get("tools"):
            calls.append(
                (
                    body["model"],
                    first in prompt,
                    second in prompt,
                    body.get("thinking") == {"type": "enabled"}
                    and body.get("reasoning_effort") in {"high", "max"},
                )
            )
        else:
            assert body.get("thinking") != {"type": "enabled"}
        data = (
            model._chunk({"role": "assistant"})
            + model._chunk({"content": "可以创作海报或三维场景。"})
            + model._chunk({}, "stop")
            + b"data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=data)

    monkeypatch.setattr(
        services.model_proxy.models,
        "transport",
        ProviderTransport(transport=httpx.MockTransport(receive)),
    )
    async with (
        loopback_application(app) as origin,
        httpx.AsyncClient(
            base_url=origin,
            headers={"Origin": "http://localhost:5175"},
            timeout=45,
            trust_env=False,
        ) as client,
    ):
        auth = await bootstrap(client)
        admin = client.headers["Authorization"]
        await _initialize(client)
        creator = _id(str(auth["userId"]), services.studio_chat.package_id, "creator")
        await _default(client, await _model(client))
        await _save_agent(client, creator, 0, instructions=first)
        await login_creator(client)
        user = client.headers["Authorization"]
        account = await services.identity.authenticate(user[7:])
        assert (await client.get("/api/admin/agents", params=PRODUCT)).status_code == 403
        client.headers["Authorization"] = admin
        await grant_studio_points(client, account.user_id, 2000)
        client.headers["Authorization"] = user
        old, _ = await _thread(client, "native-first")
        await _send(client, old, prepare=True)
        host = services.runtime.runner._hosts[account.user_id]
        assert calls == [(FLASH, True, False, True)]

        client.headers["Authorization"] = admin
        alternate = await _model(client, ALTERNATE)
        await _default(client, alternate, "entertainment")
        await _save_agent(client, creator, 1, instructions=second)
        client.headers["Authorization"] = user
        new, _ = await _thread(client, "native-second")
        await _send(client, new)
        assert calls[-1] == (ALTERNATE, False, True, True)
        await _send(client, old)
        assert len(calls) == 3 and calls[-1] == (FLASH, True, False, True)
        client.headers["Authorization"] = admin
        await _edit_model(client, alternate, enabled=False)
        client.headers["Authorization"] = user
        await _capability(client, None)
        history = await client.get(f"{BASE}/threads/{new}")
        assert history.status_code == 200, history.text
        denied = await client.post(
            f"/api/sessions/{new}/runtime/messages",
            json={"text": "检查停用后无法继续调用", "clientMessageId": uuid4().hex},
        )
        assert denied.status_code == 409 and len(calls) == 3
        assert services.runtime.runner._hosts[account.user_id] is host
