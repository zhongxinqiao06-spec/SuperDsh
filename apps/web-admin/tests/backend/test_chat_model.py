"""仅用合成目录与会话验证创作模型锁定，禁止读取宿主配置或请求真实供应商。"""

import json
from copy import deepcopy
from dataclasses import astuple
from unittest.mock import AsyncMock

import httpx
import pytest

from app.infrastructure.errors import DomainError
from app.modules.devices.service.device_service import DeviceService
from app.modules.identity.entity.bo.models import Account
from app.modules.identity.service.identity import IdentityService
from app.modules.models.service.configuration_service import ConfigurationService
from app.modules.models.service.model_service import ModelService
from app.modules.models.service.provider_transport import ProviderTransport
from app.modules.models.service.proxy_service import ModelProxyService
from app.modules.runtime.entity.bo.values import Fields
from app.modules.runtime.service.ports import RuntimeRunner
from app.modules.skills.service.binding_service import engine_tool
from app.modules.studio.service.chat_model_service import ChatModelService, FlashTarget

TARGET = FlashTarget("trusted-connection", 7, "approved-config", 4, "deepseek-flash")
ACTOR = Account("creator", "creator", (), ("products.entertainment", "models.use"), 1)


def model(**overrides: object) -> dict[str, object]:
    return {
        "id": TARGET.configuration_id,
        "revision": TARGET.configuration_revision,
        "enabled": True,
        "capability": "chat",
        "connectionId": TARGET.connection_id,
        "modelId": TARGET.model_id,
        **overrides,
    }


def entry(key: str, **metadata: object) -> dict[str, object]:
    return {
        "enabled": True,
        "selectionId": key,
        "title": "DeepSeek Flash",
        "metadata": {
            "providerId": TARGET.connection_id,
            "source": "platform",
            "model": TARGET.model_id,
            **metadata,
        },
    }


def guard(
    rows: list[dict[str, object]],
    *,
    selection: str | None = "opaque",
    session: str = "thread",
    connection_revision: int = 7,
    configuration: dict[str, object] | None = None,
) -> ChatModelService:
    configs = AsyncMock(spec=ConfigurationService)
    configs.chat_identities.return_value = [astuple(TARGET)]
    configs.catalog.return_value = {"configurations": [configuration or model()]}
    configs.resolve.return_value = {
        "configuration": model(),
        "connection": {
            "id": TARGET.connection_id,
            "scope": "platform",
            "enabled": True,
            "credentialConfigured": True,
            "revision": connection_revision,
        },
        "apiKey": "test-only-secret",
    }
    runtime = AsyncMock(spec=RuntimeRunner)

    async def call(uid: str, method: str, params: dict[str, object]) -> dict[str, object]:
        assert uid == ACTOR.user_id
        if method == "catalog.listModels":
            assert params == {"_starbridgeProduct": "entertainment"}
            return {"models": rows}
        assert method == "session.getState" and params == {"sessionId": "thread"}
        return {"state": {"sessionId": session, "selections": {"model": selection}}}

    runtime.call.side_effect = call
    return ChatModelService(configs, runtime)


async def test_selection_uses_engine_identity_and_the_authorized_parent_for_reasoning() -> None:
    rows = [
        {**entry("personal", source="personal"), "default": True},
        {**entry("opaque"), "reasoningItems": [{"selectionId": "high", "enabled": True}]},
    ]
    svc = guard(rows, selection="high")
    assert await svc.select(ACTOR) == "opaque"
    assert await svc.require_current(ACTOR, "thread") == "high"


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [entry("opaque", source="personal")],
        [entry("opaque", providerId="other")],
        [entry("opaque", model="another-model")],
        [entry("opaque"), entry("opaque", source="personal")],
        [{**entry("opaque"), "enabled": False}],
        [{**entry("other"), "reasoningItems": [{"selectionId": "opaque", "enabled": False}]}],
        [entry("another-selection")],
    ],
)
async def test_no_substitution_or_fallback(rows: list[dict[str, object]]) -> None:
    with pytest.raises(DomainError) as denied:
        await guard(rows).require_current(ACTOR, "thread")
    assert denied.value.status == 409
    assert "test-only-secret" not in denied.value.detail


@pytest.mark.parametrize(
    "config",
    [
        model(revision=5),
        model(enabled=False),
        model(capability="vision.analyze"),
        model(modelId="other"),
    ],
)
async def test_recheck_current_grant_and_config_revision(config: dict[str, object]) -> None:
    with pytest.raises(DomainError) as denied:
        await guard([entry("opaque")], configuration=config).select(ACTOR)
    assert denied.value.status == 403


async def test_unverifiable_state_or_connection_stops_work() -> None:
    rows = [entry("opaque")]
    for service in (
        guard(rows, selection=None),
        guard(rows, session="elsewhere"),
        guard(rows, connection_revision=8),
    ):
        with pytest.raises(DomainError):
            await service.require_current(ACTOR, "thread")
    with pytest.raises(DomainError):
        await guard([*rows, entry("also-approved")]).select(ACTOR)
    with pytest.raises(ValueError):
        FlashTarget("connection", 1, "configuration", 1, "")


FLASH = TARGET
CREATION_TOOL = engine_tool("creation-binding", "program")
PROTOCOL = "openai-completions"


def _program_service() -> ChatModelService:
    original = guard([])
    svc = ChatModelService(original.configurations, original.runtime)
    svc.register_program(ACTOR.user_id, CREATION_TOOL, FLASH)
    return svc


def _request() -> dict[str, object]:
    return {
        "model": FLASH.model_id,
        "tools": [{"type": "function", "function": {"name": CREATION_TOOL}}],
        "stream": True,
        "max_tokens": 4096,
    }


@pytest.mark.parametrize(
    ("options", "effort"),
    [
        ({"thinking": {"type": "disabled"}}, "high"),
        ({"max_tokens": 65536, "reasoning_effort": "max"}, "max"),
        ({"max_completion_tokens": 49152}, "high"),
    ],
)
def test_creation_uses_provider_maximum_and_preserves_effort(
    options: dict[str, object], effort: str
) -> None:
    body = {**_request(), **options}
    _program_service().request_policy(ACTOR.user_id, FLASH.connection_id, PROTOCOL, body)
    assert body["thinking"] == {"type": "enabled"}
    assert body["reasoning_effort"] == effort
    assert body["max_tokens"] == 393_216
    assert "max_completion_tokens" not in body


def test_creation_policy_requires_trusted_tool_and_bound_identity() -> None:
    svc = _program_service()
    office = ChatModelService(svc.configurations, svc.runtime, product="office")
    office.register_program(ACTOR.user_id, CREATION_TOOL, FLASH)
    others: list[tuple[ChatModelService, str, str, str, dict[str, object]]] = [
        (svc, "other-owner", FLASH.connection_id, PROTOCOL, {}),
        (svc, ACTOR.user_id, "other-connection", PROTOCOL, {}),
        (svc, ACTOR.user_id, FLASH.connection_id, "openai-responses", {}),
        (svc, ACTOR.user_id, FLASH.connection_id, PROTOCOL, {"model": "other-model"}),
        (office, ACTOR.user_id, FLASH.connection_id, PROTOCOL, {}),
        (svc, ACTOR.user_id, FLASH.connection_id, PROTOCOL, {"tools": []}),
        (svc, ACTOR.user_id, FLASH.connection_id, PROTOCOL, {"tools": [None, {}, {"function": 1}]}),
        (
            svc,
            ACTOR.user_id,
            FLASH.connection_id,
            PROTOCOL,
            {
                "tools": [
                    {
                        "type": "function",
                        "function": {"name": engine_tool("other-binding", "program")},
                    }
                ],
                "messages": [{"role": "user", "content": CREATION_TOOL}],
            },
        ),
    ]
    for service, owner, provider, protocol, options in others:
        body = {**_request(), **options}
        expected = deepcopy(body)
        service.request_policy(owner, provider, protocol, body)
        assert body == expected


async def test_only_trusted_native_request_gets_thinking_without_modifying_history() -> None:
    """使用真实代理与合成 HTTP 出口，验证创作轮、普通会话、外部直连和重放隔离。"""
    requests: list[dict[str, object]] = []

    def receive(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, content=b"ok")

    identity = AsyncMock(spec=IdentityService)
    identity.get_account.return_value = ACTOR
    models = AsyncMock(spec=ModelService)
    models.catalog.return_value = {"scope": "fixture"}
    models.resolve.return_value = {"baseUrl": "https://synthetic.invalid"}
    models.transport = ProviderTransport(transport=httpx.MockTransport(receive))
    proxy = ModelProxyService(models, identity, AsyncMock(spec=DeviceService))
    svc = _program_service()
    proxy.request_policy = svc.request_policy
    path = f"scopes/fixture/providers/{FLASH.connection_id}/{PROTOCOL}/chat/completions"
    body: Fields = {
        "model": FLASH.model_id,
        "tools": [{"type": "function", "function": {"name": CREATION_TOOL}}],
        "messages": [
            {"role": "user", "content": "示例"},
            {"role": "assistant", "tool_calls": [{"id": "old"}]},
            {"role": "assistant", "tool_calls": [{"id": "new"}], "reasoning_content": "synthetic"},
        ],
    }
    original = deepcopy(body)
    with pytest.raises(DomainError) as denied:
        await anext(proxy.stream(ACTOR.user_id, path.replace("fixture", "wrong"), body))
    assert denied.value.status == 403
    assert not requests
    assert [chunk async for chunk in proxy.stream(ACTOR.user_id, path, body)] == [b"ok"]
    assert body == original
    assert requests[0]["thinking"] == {"type": "enabled"}
    assert requests[0]["max_tokens"] == 393_216
    assert "max_completion_tokens" not in requests[0]
    assert requests[0]["messages"] == [
        {"role": "user", "content": "示例"},
        {"role": "assistant", "tool_calls": [{"id": "old"}], "reasoning_content": ""},
        {"role": "assistant", "tool_calls": [{"id": "new"}], "reasoning_content": "synthetic"},
    ]
    forwarded = proxy.forward(ACTOR, FLASH.connection_id, PROTOCOL, "chat/completions", dict(body))
    assert [chunk async for chunk in forwarded] == [b"ok"]
    assert requests[1] == original
    stripped: Fields = {"model": FLASH.model_id, "messages": original["messages"]}
    assert [chunk async for chunk in proxy.stream(ACTOR.user_id, path, stripped)] == [b"ok"]
    assert requests[2] == stripped
