"""对话创作正式装配和专属入口。始终使用独立 PostgreSQL、Redis、合成账号和临时 Home。"""

import asyncio
import json
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

import pytest
from conftest import bootstrap
from fastapi import FastAPI
from httpx import AsyncClient
from studio_director_live import login_creator
from websockets.asyncio.client import connect

from app.infrastructure.crypto import CredentialCipher
from app.infrastructure.errors import DomainError
from app.modules.models.entity.vo.startup_vo import StartupModels
from app.modules.models.service.startup_service import StartupModelService
from app.modules.skills.service.binding_service import engine_tool
from fixtures.device_connector import loopback_application

BASE = "/api/studio/chat"
MODEL_ID = "deepseek-flash"
CONFIG = {
    "connectionId": "test-provider",
    "configurationId": "test-configuration",
}


async def configure_flash(app: FastAPI) -> None:
    """平台启动后向隔离库写入合成的 Flash 配置，不调用供应商。"""
    await configure(app, "https://example.com/v1", MODEL_ID, "unused-synthetic")


async def configure(app: FastAPI, url: str, model: str, key: str) -> None:
    """通过模型同步服务配置临时库，供合成测试和显式真实验收共用。"""
    services = app.state.services
    configuration = StartupModels.model_validate(
        {
            "connections": [
                {
                    "id": CONFIG["connectionId"],
                    "name": "P0",
                    "adapter": "openai-completions",
                    "baseUrl": url,
                    "apiKey": key,
                }
            ],
            "configurations": [
                {
                    "id": CONFIG["configurationId"],
                    "connectionId": CONFIG["connectionId"],
                    "name": "P0 Flash",
                    "capability": "chat",
                    "modelId": model,
                    "parameters": {"maxTokens": 4096, "contextWindow": 1048576},
                }
            ],
            "defaults": {"chat": CONFIG["configurationId"]},
        }
    )
    await StartupModelService(
        app.state.database,
        CredentialCipher(app.state.settings.encryption_key.get_secret_value()),
        services.identity.role_exists,
    ).synchronize(configuration)


async def test_creation_isolation(platform: tuple[FastAPI, AsyncClient]) -> None:
    app, client = platform
    admin = await bootstrap(client)
    services = app.state.services
    caps = await client.get(BASE + "/capabilities")
    assert caps.status_code == 200 and caps.json() == {"enabled": False}
    await configure_flash(app)
    enabled = (await client.get(BASE + "/capabilities")).json()
    assert enabled["enabled"] and enabled["modelId"] == MODEL_ID
    assert (
        await client.post(BASE + "/threads", json={"requestKey": "first", "model": "other"})
    ).status_code == 422
    first, replay = await asyncio.gather(
        *(client.post(BASE + "/threads", json={"requestKey": "first"}) for _ in range(2))
    )
    assert first.status_code == replay.status_code == 200, (first.text, replay.text)
    assert first.json() == replay.json()
    sid = first.json()["sessionId"]
    account = await services.identity.authenticate(admin["accessToken"])
    row = await services.conversations.own(account, sid)
    target = await services.studio_chat.models.check_configuration(account)
    assert target.model_id == MODEL_ID
    assert row.source["deferredStart"]
    assert row.source["purpose"] == target.purpose(str(services.studio_chat.package["id"]))
    assert len(row.agent_binding["tools"]) == 12 and len(row.agent_binding["skills"]) == 9
    creator = first.json()["agentDefinitionId"]
    directory = (await client.get("/api/studio/catalog")).json()["agents"]
    assert creator not in {item["id"] for item in directory}
    # 不准备 DSH，不发送消息，仍能验证资源快照和实际投放集合之间的区别。
    frozen = await services.resources.bind(account, sid, creator, 1)
    await services.conversations.attach_binding(account, sid, {"bindingId": frozen.id})
    preset = await services.studio_chat.tools.preset_for(account, frozen)
    assert len(frozen.snapshots) == 22
    assert {t["logicalId"] for t in preset.snapshots if t["kind"] == "tool"} == {
        "studio_chat_inspect",
        "studio_chat_media",
        "studio_chat_review",
        "studio_chat_draw",
        "studio_chat_repair",
        "studio_chat_draft",
        "studio_chat_scene",
        "studio_chat_video",
        "studio_chat_interaction",
        "studio_chat_program",
    }
    assert len([t for t in preset.snapshots if t["kind"] == "skill"]) == 7
    instructions = next(t["instructions"] for t in preset.snapshots if t["kind"] == "agent")
    assert "studio_chat_program" in instructions and "studio_chat_scene" in instructions
    assert "Studio.terrain" not in instructions
    assert all(
        name not in str(t.get("instructions", "")) + str(t.get("description", ""))
        for t in preset.snapshots
        for name in ("studio_chat_humanmake", "studio_chat_publish")
    )
    assert any(isinstance(t.get("program"), dict) for t in frozen.snapshots)
    assert not any(isinstance(t.get("program"), dict) for t in preset.snapshots)
    # 已知参数错误必须终结该次调用，重放原拒绝且不再执行业务。真正的超时不放行。
    draft = next(t for t in preset.snapshots if t.get("logicalId") == "studio_chat_draft")
    args = {"title": "山湖", "brief": "在夜间", "width": 720, "height": 480}
    agent = services.agent_execution
    invalid = DomainError(422, "图层参数无效", "studio_tool_arguments_invalid")
    with (
        patch.object(services.studio_chat.models, "require_current", return_value="selected"),
        patch.object(services.studio_chat.tools.workers, "submit", side_effect=invalid) as worker,
    ):
        for _ in range(2):
            with pytest.raises(DomainError, match="图层参数无效"):
                await agent.tools.invoke(account, frozen, draft, "bad-draft", args, {})
        worker.assert_called_once()
        await agent.assert_binding_idle(account, sid)
        worker.side_effect = DomainError(504, "worker timed out", "worker_timeout")
        with pytest.raises(DomainError, match="timed out"):
            await agent.tools.invoke(account, frozen, draft, "timeout-draft", args, {})
        with pytest.raises(DomainError, match="unknown"):
            await agent.tools.invoke(account, frozen, draft, "timeout-draft", args, {})
        assert worker.call_count == 2
        with pytest.raises(DomainError, match="仍有工具"):
            await agent.assert_binding_idle(account, sid)
    with pytest.raises(DomainError, match="尚未开放"):
        await services.studio_chat.tools.execute(account, "studio_chat_publish", {}, {}, {})
    with pytest.raises(DomainError, match="专属入口"):
        await services.studio_chat.policy(account, "", sid, "create", row.agent_binding, {})
    with pytest.raises(DomainError, match="已变化"):
        await services.studio_chat.policy(account, "other", sid, "start", row.agent_binding, {})
    assert (await client.get(f"{BASE}/threads/{sid}/runtime")).json()["agent"][
        "status"
    ] != "running"
    assert (
        await client.put(
            f"/api/sessions/{sid}/agent-binding",
            json={
                "agentDefinitionId": first.json()["agentDefinitionId"],
                "bindingVersion": 1,
            },
        )
    ).status_code == 409
    project = (await client.post("/api/studio/projects", json={"title": "保留旧导演"})).json()["id"]
    old = await client.post(f"/api/studio/projects/{project}/conversation")
    assert old.status_code == 200, old.text
    # 快速创作、分镜和系列短剧沿用原导演。即使开启对话创作，导演绑定也要原样通过。
    director = await services.conversations.binding(account, old.json()["sessionId"])
    director_id = director["definition"]["id"]
    assert director_id != creator
    original = await services.resources.bind(account, old.json()["sessionId"], director_id)
    before = deepcopy(original.snapshots)
    assert await services.studio_chat.tools.preset_for(account, original) is original
    assert original.snapshots == before
    assert all(
        t["implementation"]["sourceId"] == "starbridge.studio"
        for t in original.snapshots
        if t["kind"] == "tool"
    )
    assert (
        await client.get(f"{BASE}/threads/{old.json()['sessionId']}/runtime")
    ).status_code == 404
    agents = (await client.get("/api/studio/catalog")).json()["agents"]
    assert agents and creator not in {item["id"] for item in agents}
    assert (
        await client.put(
            f"/api/sessions/{old.json()['sessionId']}/agent-binding",
            json={"agentDefinitionId": creator, "bindingVersion": 1},
        )
    ).status_code == 403

    await login_creator(client)
    assert (await client.post(f"{BASE}/threads/{sid}/runtime/prepare")).status_code == 404
    other = await client.post(BASE + "/threads", json={"requestKey": "first"})
    assert other.status_code == 200, other.text
    assert other.json()["sessionId"] != sid
    assert other.json()["agentDefinitionId"] != first.json()["agentDefinitionId"]
    assert not {creator, other.json()["agentDefinitionId"]} & {
        item["id"] for item in (await client.get("/api/studio/catalog")).json()["agents"]
    }


@pytest.mark.parametrize("model", [None, "not-deepseek-flash"])
async def test_unconfigured_chat_has_no_effect(
    platform: tuple[FastAPI, AsyncClient], model: str | None
) -> None:
    """没有可用的数据库模型时只能维护资源，不开放创作。"""
    app, client = platform
    await bootstrap(client)
    if model:
        await configure(app, "https://example.com/v1", model, "unused-synthetic")
    assert (await client.get(BASE + "/capabilities")).json() == {"enabled": False}
    assert (await client.post(BASE + "/tools/refresh")).status_code == 404
    assert (
        await client.post(BASE + "/threads", json={"requestKey": "disabled"})
    ).status_code == 404


async def test_chat_tool_refresh_is_explicit_and_keeps_frozen_history(
    platform: tuple[FastAPI, AsyncClient],
) -> None:
    """模拟升级前的预置清单与冻结对话。严格使用真实摘要校验和事务导入。"""
    app, client = platform
    services = app.state.services
    resources, chat = services.resources, services.studio_chat
    refresh = BASE + "/tools/refresh"
    assert (await client.post(refresh)).status_code == 401
    auth = await bootstrap(client)
    assert (await client.post(refresh)).status_code == 404
    await configure_flash(app)
    account = await services.identity.authenticate(auth["accessToken"])
    with pytest.raises(DomainError) as denied:
        await chat.refresh_tools(replace(account, permissions=()))
    assert denied.value.status == 403
    # 显式刷新不能代替首次安装，更不能让客户端传入他人的资源包。
    assert (await client.post(refresh)).status_code == 409
    source, program = "starbridge.studio-chat", "studio_chat_program"
    catalog = services.extensions.builtins
    old = deepcopy(catalog[source])
    old["version"] = "1.19.0"
    old["tools"] = [item for item in old["tools"] if item["id"] != program]
    legacy = deepcopy(chat.package)
    legacy["resources"] = [r for r in legacy["resources"] if r["key"] != program]
    for item in legacy["resources"]:
        if item["kind"] == "tool":
            item["implementation"]["version"] = old["version"]
        elif item["kind"] == "agent":
            item["toolIds"].remove(program)
    with patch.dict(catalog, {source: old}), patch.object(chat, "package", legacy):
        ids = await resources.initialize_product(account, legacy)
        tool_id = ids["studio_chat_draft"]
        original = await resources.get(account, "tool", tool_id)
        custom = await resources.save(
            account, "tool", {**original, "name": "我的构图工具"}, tool_id
        )
        response = await client.post(BASE + "/threads", json={"requestKey": "old"})
        assert response.status_code == 200, response.text
        sid = response.json()["sessionId"]
        frozen = await resources.bind(account, sid, ids["creator"], 1)
        await services.conversations.attach_binding(account, sid, {"bindingId": frozen.id})
        preset = await chat.tools.preset_for(account, frozen)
        assert all(t.get("logicalId") != program for t in preset.snapshots)
        assert all(
            program not in str(t.get("instructions", "")) + str(t.get("description", ""))
            for t in preset.snapshots
        )
        previous = await services.conversations.binding(account, sid)
        # 在旧版本实际生成候选和收据，确保升级后仍按原绑定定位文件。
        draft_tool = next(t for t in frozen.snapshots if t["id"] == tool_id)
        draw_tool = next(t for t in frozen.snapshots if t.get("logicalId") == "studio_chat_draw")
        invoke = services.agent_execution.tools.invoke
        args = {"title": "旧稿", "brief": "色板", "width": 48, "height": 32}
        with patch.object(chat.models, "require_current", return_value="selected"):
            draft = await invoke(account, frozen, draft_tool, "legacy-draft", args, {})
            draw = await invoke(
                account,
                frozen,
                draw_tool,
                "legacy-draw",
                {
                    "draftRef": draft["structuredContent"]["draftRef"],
                    "action": "draw",
                    "spec": {
                        "width": 48,
                        "height": 32,
                        "layers": [
                            {
                                "id": "block",
                                "type": "rect",
                                "box": [0, 0, 48, 32],
                                "fill": "#254E78",
                            }
                        ],
                    },
                },
                {},
            )
        ref = draw["structuredContent"]["ref"]
        url = f"{BASE}/threads/{sid}"
        candidate = f"{url}/candidates/{ref}"
        preview = await client.get(candidate + "/preview")
        assert preview.status_code == 200 and preview.content.startswith(b"\x89PNG")

    # 新建请求不允许隐式更新，失败后可以在更新完成时重用请求号。
    payload = {"requestKey": "new"}
    blocked = await client.post(BASE + "/threads", json=payload)
    assert blocked.status_code == 409 and blocked.json()["code"] == "tool_implementation_changed"
    assert (await resources.get(account, "tool", tool_id)) == custom
    updated = await client.post(refresh)
    assert updated.status_code == 200, updated.text
    assert updated.json()["updatedTools"] == len(catalog[source]["tools"])
    assert (await client.post(refresh)).json() == {"updatedTools": 0}
    current = await resources.get(account, "tool", tool_id)
    assert current["name"] == custom["name"] and current["settings"] == custom["settings"]
    assert current["version"] == custom["version"] + 1
    assert current["implementation"]["version"] == catalog[source]["version"]
    # 老会话可读、可继续，只复用原版中声明的工具，不能因整个清单升级获得新工具。
    detail = await client.get(url)
    assert detail.status_code == 200, detail.text
    assert [card["ref"] for card in detail.json()["candidates"]] == [ref]
    stages = detail.json()["toolStages"]
    assert stages[engine_tool(frozen.id, draw_tool["id"])] == "draw"
    assert "program" not in stages.values()
    for suffix in ("/preview", "/media/cover"):
        image = await client.get(candidate + suffix)
        assert image.status_code == 200 and image.content == preview.content
    compatible = await resources.authorize_binding(account, frozen.id)
    assert compatible == frozen
    with patch.object(chat.models, "require_current", return_value="selected"):
        continued = await invoke(
            account,
            compatible,
            draft_tool,
            "legacy-continue",
            {**args, "title": "续稿"},
            {},
        )
    assert continued["structuredContent"]["draftRef"]
    assert await services.conversations.binding(account, sid) == previous
    async with resources.repository.transaction() as tx:
        assert (await tx.binding(frozen.id)).snapshots == frozen.snapshots

    # 兼容仅允许精确的历史摘要，伪造版本引用不得通过授权或直接进入执行器。
    invalid = replace(deepcopy(frozen), id=str(uuid4()))
    forged = next(t["implementation"] for t in invalid.snapshots if t["id"] == tool_id)
    forged["digest"] = "0" * 64
    async with resources.repository.transaction() as tx:
        await tx.save_binding(invalid)
    with pytest.raises(DomainError) as changed:
        await resources.authorize_binding(account, invalid.id)
    assert changed.value.code == "tool_implementation_changed"
    with pytest.raises(DomainError) as changed:
        await services.extensions.execute(account, forged, args, {}, {})
    assert changed.value.code == "tool_implementation_changed"

    # 未来某个声明变化时，整个兼容清单失效，原会话仍能读历史和候选，不能继续执行。
    incompatible = deepcopy(catalog[source])
    incompatible["tools"][0]["permissions"].append("agents.manage")
    with patch.dict(catalog, {source: incompatible}):
        with pytest.raises(DomainError) as changed:
            await resources.authorize_binding(account, frozen.id)
        assert changed.value.code == "tool_implementation_changed"
        assert not services.extensions.is_builtin_draft(draft_tool["implementation"])
        assert (await client.get(url)).json()["candidates"] == detail.json()["candidates"]
        for suffix in ("/preview", "/media/cover"):
            assert (await client.get(candidate + suffix)).content == preview.content

    spoofed = {**draft_tool["implementation"], "toolId": program}
    with pytest.raises(DomainError) as changed:
        await services.extensions.execute(account, spoofed, args, {}, {})
    assert changed.value.code == "tool_implementation_changed"

    response = await client.post(BASE + "/threads", json=payload)
    assert response.status_code == 200, response.text
    new_sid = response.json()["sessionId"]
    assert new_sid != sid
    new = await resources.bind(account, new_sid, ids["creator"], 1)
    await services.conversations.attach_binding(account, new_sid, {"bindingId": new.id})
    preset = await chat.tools.preset_for(account, new)
    assert sum(t.get("logicalId") == program for t in preset.snapshots) == 1
    assert next(t["name"] for t in preset.snapshots if t["id"] == tool_id) == "我的构图工具"
    assert "首段" in next(t["instructions"] for t in preset.snapshots if t["kind"] == "agent")
    disabled = await resources.save(account, "tool", {**current, "enabled": False}, tool_id)
    assert (await client.post(refresh)).status_code == 409
    assert (await resources.get(account, "tool", tool_id)) == disabled
    for path in (url, candidate + "/preview", candidate + "/media/cover"):
        assert (await client.get(path)).status_code == 403
    with pytest.raises(DomainError) as disabled_binding:
        await resources.authorize_binding(account, frozen.id)
    assert disabled_binding.value.status == 403


async def test_chat_socket_replay(platform: tuple[FastAPI, AsyncClient]) -> None:
    """娱乐草稿通过真实本机 WS 接收并续传已持久化的分片，不启动付费生成。"""
    app, client = platform
    admin = await bootstrap(client)
    await configure_flash(app)
    services = app.state.services
    account = await services.identity.authenticate(admin["accessToken"])
    created = await client.post(BASE + "/threads", json={"requestKey": "watch"})
    sid = created.json()["sessionId"]
    row = await services.conversations.own(account, sid)
    path = "/api/sessions/" + sid
    cursor = (await client.get(path + "/snapshot")).json()["eventCursor"]

    async def append(revision: int, text: str) -> None:
        item = {
            "id": "turn-message",
            "type": "message",
            "role": "assistant",
            "sessionId": sid,
            "orderSeq": 1,
            "revision": revision,
            "content": {"text": text},
        }
        await services.conversations.projection.ingest(
            account.user_id,
            row.connector_id,
            "timeline.itemUpsert",
            {"sessionId": sid, "item": item},
        )

    async with loopback_application(app) as origin, asyncio.timeout(30):
        for revision, text in enumerate(("正在", "正在调整构图"), 1):
            ticket = await client.post(
                "/api/ws-ticket",
                json={"clientId": "watch", "scope": {"sessionId": sid}},
            )
            if revision == 2:
                await append(revision, text)
            target = origin.replace("http:", "ws:") + path + "/ws"
            async with connect(
                target + "?clientId=watch&ticket=" + ticket.json()["ticket"] + "&cursor=" + cursor
            ) as sock:
                first = json.loads(await sock.recv())
                assert first["type"] == "session.subscribed"
                if revision == 1:
                    await append(revision, text)
                event = json.loads(await sock.recv())
                assert event["type"] == (
                    "timeline.item_created" if revision == 1 else "timeline.item_updated"
                )
                assert event["payload"]["item"]["content"]["text"] == text
                if revision == 2:
                    assert first["cursor"] == event["cursor"]
                cursor = event["cursor"]


async def test_chat_delivery(platform: tuple[FastAPI, AsyncClient]) -> None:
    """选稿、拒绝、重试、版本与跨账户隔离使用真实数据库和绘图工具。"""
    app, client = platform
    admin = await bootstrap(client)
    services = app.state.services
    await configure_flash(app)
    data = (await client.post(BASE + "/threads", json={"requestKey": "choose"})).json()
    sid = data["sessionId"]
    url = f"{BASE}/threads/{sid}"
    account = await services.identity.authenticate(admin["accessToken"])
    frozen = await services.resources.bind(account, sid, data["agentDefinitionId"], 1)
    await services.conversations.attach_binding(account, sid, {"bindingId": frozen.id})

    async def call(name: str, args: dict) -> dict:
        tool = next(t for t in frozen.snapshots if t.get("logicalId") == "studio_chat_" + name)
        raw = await services.agent_execution.tools.invoke(
            account, frozen, tool, uuid4().hex, args, {}
        )
        return raw["structuredContent"]

    with patch.object(services.studio_chat.models, "require_current", return_value="selected"):
        with pytest.raises(DomainError, match="attachmentId"):
            await call("media", {"attachmentId": "not-a-session-file"})
        await services.agent_execution.assert_binding_idle(account, sid)
        draft = await call("draft", {"title": "日落", "brief": "色板", "width": 48, "height": 32})
        refs = []
        for color in ("#DE7544", "#295567"):
            draw = await call(
                "draw",
                {
                    "draftRef": draft["draftRef"],
                    "action": "draw",
                    "spec": {
                        "width": 48,
                        "height": 32,
                        "layers": [
                            {
                                "id": "block",
                                "type": "rect",
                                "box": [0, 0, 48, 32],
                                "fill": color,
                            }
                        ],
                    },
                },
            )
            refs.append(draw["ref"])
        detail = (await client.get(url)).json()
        tool = next(t for t in frozen.snapshots if t.get("logicalId") == "studio_chat_draw")
        stages = detail["toolStages"]
        assert stages[engine_tool(frozen.id, tool["id"])] == "draw"
        assert "publish" not in stages.values()
        assert all(key.startswith("bound_") for key in stages)
        assert [c["ref"] for c in detail["candidates"]] == refs, detail
        assert (await client.get("/api/studio/works?mode=chat")).json()["total"] == 0
        for i, ref in enumerate(refs):
            info = {
                "requestKey": uuid4().hex,
                "revision": i,
                "ref": ref,
                "title": "日落",
            }
            plan = await client.post(url + "/deliveries", json=info)
            assert plan.status_code == 200, plan.text
            if not i:
                cancel = await client.post(url + "/deliveries/" + plan.json()["id"] + "/cancel")
                assert cancel.json()["state"] == "cancelled", cancel.text
                info["requestKey"] = uuid4().hex
                plan = await client.post(url + "/deliveries", json=info)
            assert plan.status_code == 200, plan.text
            order = plan.json()
            assert order["state"] == "pending"
            confirm = url + "/deliveries/" + order["id"] + "/confirm"
            assert (await client.post(confirm, json={"planHash": "0" * 64})).status_code == 409
            for _ in range(2):
                saved = await client.post(confirm, json={"planHash": order["planHash"]})
                assert saved.status_code == 200, saved.text
                item = saved.json()
                assert item["version"] == i + 1 and item["state"] == "committed"
            work = BASE + "/works/" + item["workId"]
            result = (await client.get(work)).json()
            assert len(result["versions"]) == i + 1
            file = work + "/versions/" + item["id"]
            assert (await client.get(file + "/image")).content == (
                await client.get(url + "/candidates/" + ref + "/preview")
            ).content
            source = await client.get(file + "/source")
            assert source.status_code == 200 and source.json().get("action") == "draw", source.text[
                :250
            ]
        listing = (
            await client.get("/api/studio/works?includeChat=true&focusId=" + item["workId"])
        ).json()
        assert listing["focusFound"] and listing["resolvedPage"] == 1
        assert listing["items"][0]["versionId"] == item["id"]
        assert not (await client.get("/api/studio/works")).json()["items"]
        archive = await client.post(
            work + "/archive",
            json={"revision": 2, "archived": True, "requestKey": "archive"},
        )
        assert archive.status_code == 200, archive.text
        assert (await client.get("/api/studio/works?mode=chat")).json()["total"] == 0
    await login_creator(client)
    for path in (work, file + "/image", file + "/source", url):
        assert (await client.get(path)).status_code == 404


async def test_world_delivery(platform: tuple[FastAPI, AsyncClient]) -> None:
    """一个场景的镜头、视频、漫游经独立批准后，历史文件和当前成品都可复查。"""
    app, client = platform
    admin = await bootstrap(client)
    services = app.state.services
    await configure_flash(app)
    data = (await client.post(BASE + "/threads", json={"requestKey": "world"})).json()
    sid = data["sessionId"]
    url = f"{BASE}/threads/{sid}"
    account = await services.identity.authenticate(admin["accessToken"])
    frozen = await services.resources.bind(account, sid, data["agentDefinitionId"], 1)
    await services.conversations.attach_binding(account, sid, {"bindingId": frozen.id})

    async def call(name: str, **args: object) -> dict:
        tool = next(t for t in frozen.snapshots if t.get("logicalId") == "studio_chat_" + name)
        raw = await services.agent_execution.tools.invoke(
            account, frozen, tool, uuid4().hex, args, {}
        )
        return raw["structuredContent"]

    with patch.object(services.studio_chat.models, "require_current", return_value="selected"):
        size = {"width": 96, "height": 80}
        draft = await call("draft", title="星球", brief="轨道", **size)
        with pytest.raises(DomainError):
            await call("scene", action="build", draftRef=draft["draftRef"], spec={})
        await services.agent_execution.assert_binding_idle(account, sid)
        world = await call(
            "scene",
            action="build",
            draftRef=draft["draftRef"],
            spec={
                **size,
                "camera": {"eye": [0, 0, 3], "target": [0, 0, 0]},
                "meshes": [{"id": "m", "type": "sphere", "segments": 8}],
                "materials": [{"id": "red", "color": "#ff3300"}],
                "objects": [
                    {
                        "id": "ball",
                        "mesh": "m",
                        "material": "red",
                        "position": [0, 0, 0],
                    }
                ],
            },
        )
        source = {"ref": world["ref"], "sha256": world["sha256"]}
        side = await call(
            "scene",
            action="patch",
            **source,
            changes=[{"target": "camera", "set": {"eye": [2, 0, 3]}}],
        )
        movie = await call(
            "video",
            **source,
            timeline={
                **size,
                "fps": 3,
                "frames": 6,
                "tracks": [
                    {
                        "target": "camera",
                        "property": "eye",
                        "keys": [[0, 0, 0, 3], [5, 2, 0, 3]],
                    }
                ],
            },
        )
        walk = await call(
            "interaction",
            action="interaction",
            title="星球",
            views=[
                {"name": "前", "ref": world["ref"]},
                {"name": "右", "ref": side["ref"]},
            ],
            movieRef=movie["ref"],
        )
        cards = (await client.get(url)).json()["candidates"]
        assert [c["kind"] for c in cards] == ["scene", "scene", "video", "interaction"]
        assert cards[-1]["movieRef"] == movie["ref"] and cards[2]["parentRef"] == world["ref"]
        paths = []
        for i, (card, kind, role, preview) in enumerate(
            (
                (world, "scene", "image", "viewer"),
                (movie, "video", "video", "video"),
                (walk, "interaction", "interaction", "page"),
            )
        ):
            media = url + "/candidates/" + card["ref"] + "/media/"
            rendered = await client.get(media + preview)
            assert rendered.status_code == 200, rendered.text[:120]
            assert (await client.get(media + "cover")).content.startswith(b"\x89PNG")
            assert (await client.get(media + "source")).status_code == 404
            if kind != "video":
                assert rendered.headers["content-type"].startswith("text/plain")
                assert (await client.get(media + "viewer")).status_code == 200
            info = {
                "requestKey": uuid4().hex,
                "revision": i,
                "ref": card["ref"],
                "title": "星球",
            }
            plan = await client.post(url + "/deliveries", json=info)
            assert plan.status_code == 200, plan.text
            order = plan.json()
            saved = await client.post(
                url + "/deliveries/" + order["id"] + "/confirm",
                json={"planHash": order["planHash"]},
            )
            assert saved.status_code == 200, saved.text
            item = saved.json()
            work = BASE + "/works/" + item["workId"]
            file = work + "/versions/" + item["id"] + "/"
            paths.extend([media + preview, file + role, file + "source", file + preview])
            assert (await client.get(file + preview)).content == rendered.content
            assert (await client.get(file + "cover")).content.startswith(b"\x89PNG")
            assert (await client.get(file + role)).status_code == 200
            assert (await client.get(file + "source")).json()["action"] == kind
            listing = (await client.get("/api/studio/works?mode=chat")).json()["items"]
            assert len(listing) == 1 and listing[0]["mediaKind"] == kind
        assert (
            await client.post(
                work + "/archive",
                json={"revision": 3, "archived": True, "requestKey": "archive"},
            )
        ).status_code == 200
        assert (await client.get(file + "viewer")).status_code == 200
    await login_creator(client)
    for path in paths:
        assert (await client.get(path)).status_code == 404
