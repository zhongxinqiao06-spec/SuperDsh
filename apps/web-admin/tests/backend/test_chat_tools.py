"""隔离账户和真实收据。直接驱动产品工具，不需要模型、浏览器或正式工作区。"""

import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock

import pytest
from conftest import bootstrap
from fastapi import FastAPI
from httpx import AsyncClient
from PIL import Image

from app.infrastructure.errors import DomainError
from app.modules.conversations.entity.vo.conversation_dto import CreateSessionInput
from app.modules.identity.entity.bo.models import Account
from app.modules.resources.entity.bo.resources import Binding
from app.modules.skills.service.binding_service import object_value
from app.modules.studio.service.chat_model_service import ChatModelService
from app.modules.studio.service.chat_tool_service import load_chat_package
from app.workers.processes import ProcessWorkers
from toolkits.studio_chat.document import reopen_document
from toolkits.studio_chat.workspace import Workspace, sha


def square(width: int, height: int, color: str) -> dict[str, object]:
    return {
        "width": width,
        "height": height,
        "layers": [{"id": "block", "type": "rect", "fill": color, "box": [0, 0, width, height]}],
    }


def test_content_addressing_cannot_cross_scopes_or_rewrite_files(tmp_path: Path) -> None:
    one = Workspace(tmp_path, sha(b"one"))
    two = Workspace(tmp_path, sha(b"two"))
    item = one.put("draft", {"title": "茶园"})
    assert item == one.put("draft", {"title": "茶园"})
    with pytest.raises(DomainError):
        two.get(item, "draft")
    with pytest.raises(DomainError):
        one.get("draft_../other", "draft")
    with pytest.raises(DomainError):
        one.get(item, "image")
    target = next(one.directory.glob("*.json"))
    target.write_bytes(b"tampered")
    with pytest.raises(DomainError):
        one.get(item, "draft")
    with pytest.raises(DomainError):
        one.put("draft", {"title": "茶园"})
    assert target.read_bytes() == b"tampered"


def test_simultaneous_drafts_reopen_after_restart(tmp_path: Path) -> None:
    """同一稿并发提交只保留一份完整文件，新实例仍可恢复。"""
    scope = sha(b"concurrent")
    data = {"title": "峡谷", "width": 480, "height": 320}

    def save(_: int) -> str:
        return Workspace(tmp_path, scope).put("draft", data)

    with ThreadPoolExecutor(max_workers=6) as pool:
        refs = set(pool.map(save, range(20)))
    assert len(refs) == 1
    reopened = Workspace(tmp_path, scope)
    assert reopened.get(refs.pop(), "draft") == {**data, "kind": "draft"}
    assert len(list(reopened.directory.iterdir())) == 1


async def test_independent_tools_end_to_end(
    platform: tuple[FastAPI, AsyncClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    """经过真实冻结绑定、工作进程、平台确认和文件库验证无图创作、局部改图及重放。"""
    application, client = platform
    services = application.state.services
    user = await bootstrap(client)
    account: Account = await services.identity.authenticate(user["accessToken"])
    workers = ProcessWorkers(services.evidence.object_root / "test-workers")
    permitted: set[tuple[str, str, str]] = set()

    async def authorize(current: Account, session_id: str, binding_id: str) -> str:
        if (current.user_id, session_id, binding_id) not in permitted:
            raise DomainError(403, "不属于本创作会话")

        return "synthetic-purpose"

    assert "starbridge.studio-chat" in services.extensions.builtins
    models = AsyncMock(spec=ChatModelService)
    models.require_current.return_value = "synthetic-selection"
    # 复用启动时注册的实现，测试独立工具全集而非产品入口的受限子集。
    chat = services.studio_chat.tools
    monkeypatch.setattr(services.conversations, "operation_policy", None)
    monkeypatch.setattr(chat, "models", models)
    monkeypatch.setattr(chat, "authorize_session", authorize)
    monkeypatch.setattr(chat, "workers", workers)
    monkeypatch.setattr(chat, "allowed_operations", None)
    definitions = await services.resources.initialize_product(account, load_chat_package())
    conversations = services.conversations
    await conversations.devices.ensure_native(account.user_id)
    await conversations.projects.ensure_native(account.user_id)
    connector, workspace = conversations.devices.native_ids(account.user_id)

    async def create(key: str) -> Binding:
        response = await conversations.create(
            account,
            CreateSessionInput(
                connectorId=connector,
                projectId=workspace,
                clientMessageId=key,
                agentDefinitionId=definitions["creator"],
            ),
            start=False,
            product="entertainment",
        )
        session = response["session"]["id"]
        snapshot: Binding = await services.resources.bind(
            account, session, definitions["creator"], 1
        )
        await conversations.attach_binding(account, session, {"bindingId": snapshot.id})
        permitted.add((account.user_id, session, snapshot.id))
        return snapshot

    first = await create("chat-foundation-first")
    second = await create("chat-foundation-second")

    async def call(
        tool: str,
        key: str,
        arguments: dict[str, object],
        trusted: dict[str, object] | None = None,
        binding: Binding = first,
    ) -> dict[str, object]:
        resource = next(
            item for item in binding.snapshots if item["id"] == definitions["studio_chat_" + tool]
        )
        raw = await services.agent_execution.tools.invoke(
            account, binding, resource, key, arguments, trusted or {}
        )
        return (
            raw
            if "artifacts" in raw or "confirmation" in raw
            else object_value(raw.get("structuredContent"))
        )

    async def deliver(data: dict[str, object], key: str) -> tuple[dict[str, object], bytes]:
        controls = services.agent_execution.tools.controls
        run = await controls.invoke(
            account,
            first,
            "start-" + key,
            {"action": "start", "skillId": definitions["verify-revise"]},
        )
        checked = await call("review", key + "-check", {"ref": data["ref"]})
        assert checked["passed"] is True and checked["visualReviewed"] is False
        assert checked["sourceReopened"] is True and checked["sha256"] == data["sha256"]
        args = {"ref": data["ref"], "sha256": checked["sha256"]}
        with pytest.raises(DomainError) as changed:
            await call("publish", key + "-swap", {**args, "ref": "image_" + "0" * 64})
        assert changed.value.status == 409
        proposal = await call("publish", key, args)
        assert proposal["confirmation"] and "artifacts" not in proposal
        assert object_value(proposal["plan"])["includesBase"] == (key == "edited")
        approved = {"phase": "confirm-execute", "confirmation": proposal["confirmation"]}
        with pytest.raises(DomainError):
            await call(
                "publish", key, {}, {"phase": "confirm-execute", "confirmation": {"proof": "fake"}}
            )
        final = await call("publish", key, {}, approved)
        assert final == await call("publish", key, {}, approved)
        assert "_pendingArtifacts" not in final and "objectKey" not in json.dumps(final)
        delivered: dict[str, bytes] = {}
        for output in cast(list[dict[str, object]], final["artifacts"]):
            content, entry = await services.files.read(account, output["fileId"])
            assert entry["sha256"] == output["sha256"] == sha(content)
            delivered[str(output["mediaType"])] = content
        assert len(delivered) == 2
        source = json.loads(delivered["application/json"])
        mime = "video/mp4" if key == "motion" else "image/png"
        assert sha(delivered[mime]) == data["sha256"]
        if key == "motion":
            assert source["action"] == "video" and source["document"]["action"] == "scene"
        else:
            assert reopen_document(source).png == delivered[mime]
        finished = await controls.invoke(
            account,
            first,
            "finish-" + key,
            {
                "action": "submit",
                "runId": run["runId"],
                "outputJson": json.dumps({"summary": "已核验成果和可编辑源稿"}),
            },
        )
        assert finished["state"] == "completed"
        return source, delivered[mime]

    try:
        draft = await call(
            "draft",
            "start",
            {"title": "几何习作", "brief": "只做一张图", "width": 48, "height": 32},
        )
        draw = await call(
            "draw",
            "one",
            {"action": "draw", "draftRef": draft["draftRef"], "spec": square(48, 32, "#DD7744")},
        )
        preview = await chat.preview(account, first.session_id, first.id, str(draw["ref"]))
        assert sha(preview) == draw["sha256"]
        with pytest.raises(DomainError):
            await chat.preview(account, second.session_id, second.id, str(draw["ref"]))
        with pytest.raises(DomainError):
            await chat.preview(account, first.session_id, first.id, str(draft["draftRef"]))
        source, image = await deliver(draw, "plain")
        assert image == preview
        assert source["action"] == "draw"
        with pytest.raises(DomainError):
            await call(
                "inspect", "cross", {"action": "measure", "ref": draw["ref"]}, binding=second
            )
        with pytest.raises(DomainError) as skipped:
            await call("publish", "skip", {"ref": draw["ref"], "sha256": draw["sha256"]})
        assert skipped.value.status == 409
        with pytest.raises(DomainError):
            await call("inspect", "paths", {"action": "view", "ref": draw["ref"], "path": "secret"})

        uploaded = await conversations.attachments.upload(
            account, first.session_id, "original.png", image, "image/png"
        )
        media = await call("media", "image", {"attachmentId": uploaded["fileId"]})
        assert media["sha256"] == draw["sha256"]
        with pytest.raises(DomainError):
            await call("media", "other-image", {"attachmentId": uploaded["fileId"]}, binding=second)
        area = [5, 2, 7, 9]
        edit = await call(
            "draw",
            "edit",
            {
                "action": "edit",
                "draftRef": draft["draftRef"],
                "sourceRef": media["ref"],
                "region": area,
                "spec": square(7, 9, "#00DDFF"),
            },
        )
        difference = await call(
            "inspect",
            "compare",
            {"action": "diff", "ref": draw["ref"], "otherRef": edit["ref"], "region": area},
        )
        assert difference["changedPixels"] == 63 and difference["outsideChangedPixels"] == 0
        crop = await call("inspect", "crop", {"action": "view", "ref": edit["ref"], "region": area})
        assert (crop["width"], crop["height"]) == (7, 9)
        sheet = await call(
            "draw",
            "sheet",
            {
                "action": "sheet",
                "draftRef": draft["draftRef"],
                "refs": [draw["ref"], edit["ref"]],
            },
        )
        assert sheet["candidate"] is False
        for purpose, item in (("crop", crop), ("sheet", sheet)):
            content = await chat.preview(account, first.session_id, first.id, str(item["ref"]))
            assert sha(content) == item["sha256"]
            with pytest.raises(DomainError) as rejected:
                await call("review", "reject-" + purpose, {"ref": item["ref"]})
            assert rejected.value.status == 422
        edited, second_image = await deliver(edit, "edited")
        with Image.open(BytesIO(second_image)) as actual:
            assert actual.getpixel((5, 2)) == (0, 221, 255, 255)
        layers = object_value(edited["spec"])["layers"]
        assert isinstance(layers, list)
        layers[0]["fill"] = "#000000"
        assert reopen_document(edited).png != second_image
        evidence = await call("inspect", "grid", {"ref": draw["ref"], "action": "evidence"})
        assert evidence["sha256"] == draw["sha256"] and evidence["visualReviewed"] is False
        revised = await call(
            "repair",
            "touch",
            {
                "ref": draw["ref"],
                "sha256": draw["sha256"],
                "changes": [{"id": "block", "set": {"fill": "#004499"}}],
            },
        )
        assert revised["parentRef"] == draw["ref"] and revised["sha256"] != draw["sha256"]
        space = await call(
            "draft",
            "space",
            {
                "title": "球体",
                "brief": "先验立体",
                "width": 96,
                "height": 80,
                "policy": {"visibleIds": ["ball"]},
            },
        )
        world = await call(
            "scene",
            "build",
            {
                "draftRef": space["draftRef"],
                "action": "build",
                "spec": {
                    "width": 96,
                    "height": 80,
                    "camera": {"eye": [0, 0, 3], "target": [0, 0, 0]},
                    "meshes": [{"id": "m", "type": "sphere", "segments": 8}],
                    "materials": [{"id": "red", "color": "#ff3300"}],
                    "objects": [
                        {"id": "ball", "mesh": "m", "material": "red", "position": [0, 0, 0]}
                    ],
                },
            },
        )
        assert object_value(world["projection"])["visibleObjects"] == ["ball"]
        movie = await call(
            "video",
            "animate",
            {
                "ref": world["ref"],
                "sha256": world["sha256"],
                "timeline": {
                    "width": 96,
                    "height": 80,
                    "fps": 4,
                    "frames": 4,
                    "tracks": [
                        {
                            "target": "object:ball",
                            "property": "position",
                            "keys": [[0, 0, 0, 0], [3, 0.5, 0, 0]],
                        }
                    ],
                },
            },
        )
        frame = await call("inspect", "still", {"ref": movie["ref"], "action": "frame", "frame": 2})
        assert frame["frame"] == 2 and frame["width"] == 96
        await deliver(movie, "motion")
        models.require_current.side_effect = ("synthetic-selection", "other-selection")
        with pytest.raises(DomainError) as switched:
            await call("inspect", "switch", {"ref": draw["ref"], "action": "measure"})
        assert switched.value.status == 409
        permitted.clear()
        with pytest.raises(DomainError) as unavailable:
            await chat.preview(account, first.session_id, first.id, str(draw["ref"]))
        assert unavailable.value.status == 403
        with pytest.raises(DomainError) as revoked:
            await call("review", "denied", {"ref": draw["ref"]})
        assert revoked.value.status == 403
    finally:
        await workers.close()
