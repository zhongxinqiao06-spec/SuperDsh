"""仅用合成目录与会话验证创作模型锁定，禁止读取宿主配置或请求真实供应商。"""

from unittest.mock import AsyncMock

import pytest

from app.infrastructure.errors import DomainError
from app.modules.identity.entity.bo.models import Account
from app.modules.models.service.configuration_service import ConfigurationService
from app.modules.runtime.service.ports import RuntimeRunner
from app.modules.studio.service.chat_model_service import ChatModelService, FlashTarget

TARGET = FlashTarget("trusted-connection", 7, "approved-config", 4, "synthetic-flash")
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
    return ChatModelService(configs, runtime, TARGET)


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
