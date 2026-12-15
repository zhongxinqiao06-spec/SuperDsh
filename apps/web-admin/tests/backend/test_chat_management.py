"""在独立数据库验证娱乐资源管理与专属创作入口，不访问供应商或启动引擎。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

import pytest
from conftest import bootstrap, complete_initial_login
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from studio_director_live import login_creator
from test_initial_admin import INITIAL_ADMIN

from app.infrastructure.configuration import Settings
from app.infrastructure.errors import DomainError
from app.main import create_app
from app.modules.agents.entity.vo.agent_vo import AgentInput
from app.modules.extensions.entity.vo.extensions import ToolInput
from app.modules.identity.entity.bo.models import Account
from app.modules.models.entity.vo.model_vo import ConfigurationInput
from app.modules.resources.entity.bo.resources import Binding
from app.modules.skills.entity.vo.management import SkillInput
from app.modules.studio.service.chat_tool_service import load_chat_package

PRODUCT = {"product": "entertainment"}
ADMIN = "/api/admin/"
BASE = "/api/studio/chat"
OFFICE = "/api/office/chat"
FLASH = "deepseek-flash"
ALTERNATE = "deepseek-v4.1-flash"


def _id(owner: str, package: str, key: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"{owner}:{package}:{key}"))


async def _initialize(client: AsyncClient) -> None:
    response = await client.post(ADMIN + "agents/initialize", params=PRODUCT, json={})
    assert response.status_code == 200, response.text


async def _list(client: AsyncClient, path: str) -> dict[str, dict[str, Any]]:
    result = await client.get(ADMIN + path, params={**PRODUCT, "pageSize": 100})
    assert result.status_code == 200, result.text
    return {item["id"]: item for item in result.json()["items"]}


async def _save_agent(
    client: AsyncClient, identifier: str, revision: int, *, status: int = 200, **changes: object
) -> None:
    # 重读资源版本，确保测试中的旧发布版本冲突独立于本地编辑冲突。
    item = (await _list(client, "agents"))[identifier]
    body = {k: item[k] for k in AgentInput.model_fields if k in item}
    body.update(changes, presetRevision=revision)
    response = await client.put(ADMIN + "agents/" + identifier, params=PRODUCT, json=body)
    assert response.status_code == status, response.text


async def _thread(client: AsyncClient, key: str) -> tuple[str, str]:
    result = await client.post(BASE + "/threads", json={"requestKey": key})
    assert result.status_code == 200, result.text
    return result.json()["sessionId"], result.json()["agentDefinitionId"]


async def _freeze(app: FastAPI, account: Account, thread: tuple[str, str]) -> Binding:
    services = app.state.services
    sid, identifier = thread
    frozen = await services.resources.bind(account, sid, identifier, 1)
    await services.conversations.attach_binding(account, sid, {"bindingId": frozen.id})
    return frozen


async def _first_message(app: FastAPI, account: Account, sid: str) -> Binding:
    """走首发时真实的会话修订查询与冻结逻辑，只替换最后一步向 DSH 安装的网络调用。"""
    bindings = app.state.services.agent_execution.binding
    with patch.object(bindings, "_install", return_value={}) as install:
        await bindings.prepare(account, sid, {})
        install.assert_awaited_once()
    return await bindings.frozen(account, sid)


async def _model(client: AsyncClient, name: str = FLASH) -> dict[str, Any]:
    """由管理接口写入真实连接和模型记录，不访问合成供应商。"""
    connection = await client.post(
        ADMIN + "models/connections",
        json={
            "name": name,
            "adapter": "openai-completions",
            "baseUrl": "https://models.synthetic.invalid/v1",
            "apiKey": "fixture-only",
        },
    )
    assert connection.status_code == 200 and connection.json()["credentialConfigured"]
    result = await client.post(
        ADMIN + "models/configurations",
        json={
            "name": name,
            "connectionId": connection.json()["id"],
            "capability": "chat",
            "modelId": name,
        },
    )
    assert result.status_code == 200, result.text
    return result.json()


async def _default(client: AsyncClient, model: dict[str, Any] | None, product: str = "") -> None:
    if product:
        route = ADMIN + f"products/{product}/model-defaults/chat"
        body = {"configurationId": model["id"] if model else None}
    else:
        route = ADMIN + "models/defaults/chat"
        body = {"configurationId": model["id"] if model else None, "revision": 0}
    response = await client.put(route, json=body)
    assert response.status_code == 200, response.text


async def _edit_model(
    client: AsyncClient, model: dict[str, Any], **changes: object
) -> dict[str, Any]:
    body = {field: model[field] for field in ConfigurationInput.model_fields if field in model}
    result = await client.patch(
        ADMIN + "models/configurations/" + model["id"], json={**body, **changes}
    )
    assert result.status_code == 200, result.text
    return result.json()


async def _capability(client: AsyncClient, expected: str | None, base: str = BASE) -> None:
    result = await client.get(base + "/capabilities")
    assert result.status_code == 200, result.text
    assert result.json()["enabled"] is (expected is not None)
    assert result.json().get("modelId") == expected


@pytest.mark.parametrize("platform_settings", [INITIAL_ADMIN])
@pytest.mark.parametrize("chat_available", [False, True])
async def test_studio_packages_ready_before_first_request(
    chat_available: bool,
    platform: tuple[FastAPI, AsyncClient],
) -> None:
    """先查持久状态，再登录查看目录，防止登录或读取列表时临时初始化造成误判。"""
    app, client = platform
    services, settings = app.state.services, app.state.settings
    async with services.identity.repository.transaction() as tx:
        (admin,) = await tx.users()
    account = await services.identity.get_account(admin.id)
    for package in (services.studio_agent.package, load_chat_package()):
        assert (await services.resources.package_status(account, package))["initialized"]
    login = await client.post(
        "/api/auth/login",
        json={
            "identifier": settings.initial_admin_username,
            "password": settings.initial_admin_password.get_secret_value(),
        },
    )
    assert login.status_code == 200
    client.headers["Authorization"] = "Bearer " + login.json()["accessToken"]
    if chat_available:
        await _default(client, await _model(client))
    agents = await _list(client, "agents")
    assert len(agents) == 2
    assert {
        entry["preset"]["kind"]: entry["preset"]["runtimeAvailable"] for entry in agents.values()
    } == {
        "director": True,
        "creator": chat_available,
    }
    await login_creator(client)
    assert (await client.get(ADMIN + "agents", params=PRODUCT)).status_code == 403
    assert (
        await client.post(ADMIN + "agents/initialize", params=PRODUCT, json={})
    ).status_code == 403


async def test_director_distribution_without_chat(
    platform: tuple[FastAPI, AsyncClient],
) -> None:
    app, client = platform
    auth = await bootstrap(client)
    services = app.state.services
    account = await services.identity.authenticate(auth["accessToken"])
    await _initialize(client)
    agents = await _list(client, "agents")
    studio = services.studio_agent.package["id"]
    director = _id(account.user_id, studio, "director")
    assert agents[director]["preset"] == {
        "kind": "director",
        "scope": "platform",
        "revision": 0,
        "active": False,
        "runtimeAvailable": True,
    }
    package = load_chat_package()
    creator = _id(account.user_id, str(package["id"]), "creator")
    assert agents[creator]["preset"]["runtimeAvailable"] is False
    assert (await services.resources.package_status(account, package))["initialized"]
    tool = _id(account.user_id, str(package["id"]), "studio_chat_program")
    reference = (await _list(client, "tools"))[tool]["implementation"]
    # 声明已注册，合法的读指令也必须由宿主携带会话授权才能执行。
    with pytest.raises(DomainError) as disabled:
        await services.extensions.execute(
            account, reference, {"action": "read", "name": "main"}, {}, {}
        )
    assert disabled.value.status == 403
    await _save_agent(client, director, 0, status=422, toolIds=[tool])
    assert (await _list(client, "agents"))[director]["version"] == agents[director]["version"]
    await _save_agent(client, creator, 0, instructions="启用后先确认画幅。")
    await _capability(client, None)
    assert (
        await client.post(BASE + "/threads", json={"requestKey": "disabled"})
    ).status_code == 404
    await _save_agent(client, director, 0, instructions="先检查分镜中的镜头跨度。")
    assert (await client.delete(ADMIN + "agents/" + director, params=PRODUCT)).status_code == 409
    await login_creator(client)
    user = await services.identity.authenticate(client.headers["Authorization"][7:])
    with pytest.raises(DomainError) as other:
        await services.resources.published_bundle(user, director)
    assert other.value.status == 403
    project = (await client.post("/api/studio/projects", json={"title": "分镜"})).json()["id"]
    response = await client.post(f"/api/studio/projects/{project}/conversation")
    assert response.status_code == 200, response.text
    sid = response.json()["sessionId"]
    binding = await services.conversations.binding(user, sid)
    identifier = _id(user.user_id, studio, "director")
    assert binding["definition"]["id"] == identifier
    assert binding["definition"]["instructions"] == "先检查分镜中的镜头跨度。"
    frozen = await _freeze(app, user, (sid, identifier))
    assert next(row for row in frozen.snapshots if row["id"] == identifier)["instructions"] == (
        "先检查分镜中的镜头跨度。"
    )
    assert _id(user.user_id, studio, "studio_read") in binding["definition"]["toolIds"]


@asynccontextmanager
async def _started(settings: Settings) -> AsyncIterator[tuple[FastAPI, AsyncClient]]:
    """复用隔离库与临时 Home，退出生命周期后才创建下一实例。"""
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app),
            base_url=settings.public_origin,
            headers={"Origin": settings.public_origin},
        ) as client,
    ):
        yield app, client


async def test_live_defaults_are_product_scoped_and_fail_closed(
    platform: tuple[FastAPI, AsyncClient],
) -> None:
    """同一应用内变更默认项，停用覆盖项不得偷偷切回平台模型。"""
    app, client = platform
    auth = await bootstrap(client)
    await _initialize(client)
    creator = _id(str(auth["userId"]), str(load_chat_package()["id"]), "creator")

    async def check(studio: str | None, office: str | None) -> None:
        await _capability(client, studio)
        # 本用例只隔离办公端的本机文档渲染依赖，模型读取仍经过产品授权。
        with patch.object(app.state.services.office_chat.previews, "command", return_value="test"):
            await _capability(client, office, OFFICE)
        item = (await _list(client, "agents"))[creator]
        assert item["preset"]["runtimeAvailable"] is (studio is not None)

    await check(None, None)
    await _default(client, await _model(client))
    await check(FLASH, FLASH)
    await _default(client, await _model(client, "standard-chat"), "office")
    await check(FLASH, None)
    alternate = await _model(client, ALTERNATE)
    await _default(client, alternate, "entertainment")
    await check(ALTERNATE, None)
    await _default(client, None, "office")
    await check(ALTERNATE, FLASH)
    alternate = await _edit_model(client, alternate, enabled=False)
    await check(None, FLASH)
    assert (
        await client.post(BASE + "/threads", json={"requestKey": "disabled"})
    ).status_code == 404
    alternate = await _edit_model(client, alternate, enabled=True)
    await check(ALTERNATE, FLASH)
    await _thread(client, "re-enabled")
    await _default(client, None, "entertainment")
    await check(FLASH, FLASH)


async def _selection(
    app: FastAPI,
    account: Account,
    sid: str,
    models: list[dict[str, Any]],
    current: str | None = None,
) -> str:
    """仅代替 DSH 目录和实际选择读数，真实运行策略须自行核对所属产品、会话及模型修订。"""
    services = app.state.services
    session = await services.conversations.own(account, sid)

    async def call(owner: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert owner == account.user_id
        if method == "session.getState":
            assert params["sessionId"] == sid
            return {"sessionId": sid, "selections": {"model": current}}
        assert method == "catalog.listModels" and params["_starbridgeProduct"] == "entertainment"
        return {
            "models": [
                {
                    "selectionId": "dsh-" + model["id"],
                    "enabled": True,
                    "metadata": {
                        "source": "platform",
                        "providerId": model["connectionId"],
                        "model": model["modelId"],
                    },
                }
                for model in models
            ]
        }

    params: dict[str, Any] = {"content": "检查历史会话的模型绑定"}
    with patch.object(services.runtime, "call", side_effect=call):
        await services.conversations.operation_policy(
            account,
            session.source["purpose"],
            sid,
            "message" if current else "start",
            session.agent_binding,
            params,
        )
    return str(params["selections"]["model"])


@pytest.mark.parametrize("changed", ["configuration", "connection"])
async def test_live_model_switch_pins_sessions_and_rechecks_current_grants(
    platform: tuple[FastAPI, AsyncClient],
    changed: str,
) -> None:
    """默认项变化只影响新会话，旧会话不能被换模或绕过修订和角色检查。"""
    app, client = platform
    services = app.state.services
    await bootstrap(client)
    admin = client.headers["Authorization"]
    first, second = await _model(client), await _model(client, ALTERNATE)
    await _default(client, first)
    await login_creator(client)
    token = client.headers["Authorization"]
    user = await services.identity.authenticate(token[7:])
    before = await services.studio_chat.models.check_configuration(user)
    old, _ = await _thread(client, "first")
    client.headers["Authorization"] = admin
    await _default(client, second, "entertainment")
    client.headers["Authorization"] = token
    await _capability(client, ALTERNATE)
    new, _ = await _thread(client, "second")
    assert (await services.conversations.own(user, old)).source["purpose"] == before.purpose(
        str(services.studio_chat.package["id"])
    )
    models = [first, second]
    original, selected = ("dsh-" + item["id"] for item in models)
    assert await _selection(app, user, old, models) == original
    assert await _selection(app, user, new, models) == selected
    assert await _selection(app, user, old, models, original) == original
    with pytest.raises(DomainError) as swapped:
        await _selection(app, user, old, models, selected)
    assert swapped.value.status == 409
    client.headers["Authorization"] = admin
    if changed == "configuration":
        await _edit_model(client, first, name="修订后的旧模型")
    else:
        result = await client.patch(
            ADMIN + "models/connections/" + first["connectionId"],
            json={
                "revision": 1,
                "name": FLASH,
                "adapter": "openai-completions",
                "baseUrl": "https://models.synthetic.invalid/v1",
                "enabled": False,
            },
        )
        assert result.status_code == 200, result.text
    with pytest.raises(DomainError) as outdated:
        await _selection(app, user, old, models, original)
    assert outdated.value.status == 409
    assert await _selection(app, user, new, models, selected) == selected
    await _edit_model(client, second, roleIds=["admin"])
    client.headers["Authorization"] = token
    assert (
        await client.post(BASE + "/threads", json={"requestKey": "restricted"})
    ).status_code == 403


async def test_product_manager_shares_director_revision(platform_configuration: Settings) -> None:
    """重启为产品管理员自动装配，发布与平台管理员共用同一修订号。"""
    async with _started(platform_configuration) as (app, client):
        auth = await bootstrap(client)
        await _initialize(client)
        package = app.state.services.studio_agent.package["id"]
        director = _id(str(auth["userId"]), package, "director")
        await _save_agent(client, director, 0, instructions="先检查场景切换。")
        name, password = "director-manager", "Synthetic-director-manager-123!"
        created = await client.post(
            ADMIN + "users",
            json={
                "username": name,
                "displayName": name,
                "roles": ["entertainment_admin"],
                "password": password,
            },
        )
        assert created.status_code == 201
        token = await complete_initial_login(client, name, password)
    async with _started(platform_configuration) as (app, client):
        client.headers["Authorization"] = "Bearer " + str(token["accessToken"])
        manager = str(token["userId"])
        agent = _id(manager, package, "director")
        items = await _list(client, "agents")
        assert _id(manager, app.state.services.studio_chat.package["id"], "creator") in items
        item = items[agent]
        assert item["preset"]["scope"] == "platform" and item["preset"]["revision"] == 1
        assert item["instructions"] == "先检查场景切换。"
        await _save_agent(client, agent, 1, instructions="再检查场景时长。")
        client.headers["Authorization"] = "Bearer " + str(auth["accessToken"])
        await _save_agent(client, director, 1, status=409, instructions="旧版草稿")
        updated = (await _list(client, "agents"))[director]
        assert updated["preset"]["revision"] == 2
        assert updated["instructions"] == "再检查场景时长。"


async def test_creator_distribution_preserves_identity_and_old_bindings(
    platform: tuple[FastAPI, AsyncClient],
) -> None:
    app, client = platform
    auth = await bootstrap(client)
    services = app.state.services
    account = await services.identity.authenticate(auth["accessToken"])
    # 有管理权限但不能交付的账号仍可沿用原目录，不强迫其安装未获授权的作品工具。
    limited = replace(
        account, permissions=tuple(p for p in account.permissions if p != "files.write")
    )
    await services.resources.initialize_management(limited)
    status = await services.resources.package_status(account, services.studio_chat.package)
    assert not status["initialized"]
    await _initialize(client)
    await _default(client, await _model(client))
    agents = await _list(client, "agents")
    package = services.studio_chat.package["id"]
    director = _id(account.user_id, services.studio_agent.package["id"], "director")
    creator = _id(account.user_id, package, "creator")
    assert agents[creator]["preset"] == {
        "kind": "creator",
        "scope": "platform",
        "revision": 0,
        "active": False,
        "runtimeAvailable": True,
    }
    skill = _id(account.user_id, package, "intent-organize")
    tool = _id(account.user_id, package, "studio_chat_draft")
    assert skill in agents[creator]["skillIds"] and tool in agents[creator]["toolIds"]
    admin = client.headers["Authorization"]
    await login_creator(client)
    token = client.headers["Authorization"]
    user = await services.identity.authenticate(token[7:])
    previous = await _freeze(app, user, await _thread(client, "before-edit"))
    sid, target = await _thread(client, "not-started")
    assert target == _id(user.user_id, package, "creator")
    original = await services.resources.published_bundle(user, target)
    assert (await client.get(ADMIN + "agents", params=PRODUCT)).status_code == 403
    client.headers["Authorization"] = admin
    updates: list[tuple[str, str, type[SkillInput | ToolInput], str, str]] = [
        ("skills", "intent-organize", SkillInput, "instructions", "有参考时先记录留白范围。"),
        ("tools", "studio_chat_draft", ToolInput, "description", "保存构图与留白要求。"),
    ]
    for path, key, schema, field, value in updates:
        identifier = _id(account.user_id, package, key)
        item = (await _list(client, path))[identifier]
        if identifier == tool:
            assert item["implementation"]["toolId"] == "studio_chat_draft"
        body = {k: item[k] for k in schema.model_fields if k in item}
        body[field] = value
        url = ADMIN + path + "/" + identifier
        saved = await client.put(url, params=PRODUCT, json=body)
        assert saved.status_code == 200, saved.text
        assert (await client.put(url, params=PRODUCT, json=body)).status_code == 409

    # 修改依赖不影响线上，保存已发布的智能体后才整体投放。
    assert await services.resources.published_bundle(user, target) == original
    await _save_agent(client, creator, 0, instructions="新稿保留 4:3 构图。")
    await _save_agent(client, creator, 0, status=409, instructions="过期草稿")
    await _initialize(client)
    agents = await _list(client, "agents")
    assert agents[creator]["preset"] == {
        "kind": "creator",
        "scope": "platform",
        "revision": 1,
        "active": True,
        "runtimeAvailable": True,
    }
    assert agents[director]["preset"]["revision"] == 0
    await _save_agent(client, director, 0, instructions="分镜优先检查轴线。")
    assert (await services.resources.authorize_binding(user, previous.id)) == previous
    delayed = await _first_message(app, user, sid)
    assert delayed.snapshots == previous.snapshots

    client.headers["Authorization"] = token
    current = await _freeze(app, user, await _thread(client, "after-edit"))
    pending, _ = await _thread(client, "before-revoke")
    preset = await services.studio_chat.tools.preset_for(user, current)
    projected = {row["id"]: row for row in preset.snapshots}
    bundle = await services.resources.published_bundle(user, target)
    assert bundle["definition"]["presetRevision"] == 1
    assert bundle["definition"]["instructions"] == "新稿保留 4:3 构图。"
    assert "新稿保留 4:3 构图。" in str(projected[target]["instructions"])
    assert "分镜优先检查轴线。" not in str(current.snapshots)
    assert not {creator, skill, tool}.intersection(row["id"] for row in current.snapshots)
    for _, key, _, field, value in updates:
        local = _id(user.user_id, package, key)
        assert projected[local][field] == value
        assert value not in str(previous.snapshots)
    # 撤回只改变之后新建会话，分镜导演的独立发布继续有效。
    client.headers["Authorization"] = admin
    await _save_agent(client, creator, 1, published=False)
    agents = await _list(client, "agents")
    assert agents[creator]["preset"]["revision"] == 2 and not agents[creator]["preset"]["active"]
    assert agents[director]["preset"]["revision"] == 1 and agents[director]["preset"]["active"]
    client.headers["Authorization"] = token
    restored = await _freeze(app, user, await _thread(client, "after-revoke"))
    assert restored.snapshots == previous.snapshots
    assert await services.resources.authorize_binding(user, current.id) == current
    pinned = await _first_message(app, user, pending)
    assert pinned.snapshots == current.snapshots
