"""办公对话创作入口。专用助手、用途和模型选择由产品签发，沿用办公确认与成果服务。"""

import asyncio
import json
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from app.infrastructure.errors import DomainError
from app.modules.conversations.entity.vo.conversation_dto import CreateSessionInput, MessageInput
from app.modules.conversations.service.conversation_service import ConversationService
from app.modules.identity.entity.bo.models import Account
from app.modules.resources.service.resources import ResourceService
from app.modules.skills.service.binding_service import object_value
from app.modules.studio.service.chat_model_service import ChatModelService
from toolkits.office.preview import PreviewService

OFFICE_PACKAGE = "starbridge-office-chat"
OFFICE_AGENT = OFFICE_PACKAGE + ":creator"
TOOLS = {"presentation_report", "spreadsheet_report", "document_report", "illustration_render"}
Policy = Callable[[Account, str, str, str, dict[str, object], dict[str, object]], Awaitable[None]]


def office_package() -> dict:
    """复用已锁定的 Office 实现声明，只安装四个本地办公工具，不继承其他模型绑定。"""
    folder = Path(__file__).resolve().parents[4] / "resources"
    package = json.loads((folder / "office-chat-package.json").read_text("utf-8"))
    defaults = json.loads((folder / "default-package.json").read_text("utf-8"))
    tools = [
        {**item, "product": "office"}
        for item in defaults["resources"]
        if item["kind"] == "tool" and item["key"] in TOOLS
    ]
    if package["id"] != OFFICE_PACKAGE or {item["key"] for item in tools} != TOOLS:
        raise RuntimeError("办公创作包缺少必需工具")
    # Windows 桌面预览使用已有中文字体，服务器沿用部署内的思源黑体。
    if (
        os.name == "nt"
        and (Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/msyh.ttc").is_file()
    ):
        for tool in tools:
            if tool["key"] == "presentation_report":
                tool["settings"] = {"designTheme": {"fontFace": "Microsoft YaHei"}}
    package["resources"] = [*tools, *package["resources"]]
    return package


def require_office(account: Account) -> None:
    """创作必需权限在受理、对话和审批时重新检查。"""
    for permission in (
        "products.office",
        "sessions.read",
        "sessions.run",
        "models.use",
        "files.read",
        "files.write",
    ):
        account.require(permission)


class OfficeChatService:
    """只装配本人的办公资源。无独立队列或第二个模型循环。"""

    def __init__(
        self,
        models: ChatModelService,
        resources: ResourceService,
        conversations: ConversationService,
        previews: PreviewService,
        other: Policy,
    ) -> None:
        self.models, self.resources, self.conversations = models, resources, conversations
        self.previews, self.other = previews, other
        self.package = office_package()

    def _creator(self, account: Account, bundle: dict) -> bool:
        owner = str(bundle.get("resourceOwnerId", account.user_id))
        return object_value(bundle.get("definition")).get("id") == str(
            uuid5(NAMESPACE_URL, owner + ":" + OFFICE_AGENT)
        )

    async def policy(
        self, account: Account, purpose: str, sid: str, action: str, binding: dict, params: dict
    ) -> None:
        """娱乐和普通会话沿用既有策略，禁止在通用创建、换绑和切换模型时绕过专用入口。"""
        if not purpose.startswith(OFFICE_PACKAGE + ":"):
            if (
                self._creator(account, binding)
                or action == "rebind"
                and self._creator(account, params)
            ):
                raise DomainError(403, "请从办公对话创作入口发起")
            await self.other(account, purpose, sid, action, binding, params)
            return
        require_office(account)
        if binding.get("resourceOwnerId", account.user_id) != account.user_id or not self._creator(
            account, binding
        ):
            raise DomainError(409, "办公创作模型配置或助手已变化，请新建对话")
        if action == "create":
            await self.models.verify_default(account, purpose, OFFICE_PACKAGE)
            return
        if action not in {"start", "message", "notice"} or params.get("runtimeOptions"):
            raise DomainError(409, "办公创作已锁定助手和模型")
        selection = (
            await self.models.select(account, purpose=purpose)
            if action == "start"
            else await self.models.require_current(account, sid, purpose=purpose)
        )
        if params.get("selections", {}) not in ({}, {"model": selection}):
            raise DomainError(409, "请选择当前已核实的办公模型")
        if action != "notice":
            params["selections"] = {"model": selection}

    async def capabilities(self, account: Account) -> dict:
        """读取资格时不创建资源，不唤起执行端。"""
        require_office(account)
        target = await self.models.capability_target(account)
        if target is None:
            return {"enabled": False}
        await asyncio.to_thread(self.previews.command)
        return {
            "enabled": True,
            "modelId": target.model_id,
            "formats": ["pptx", "xlsx", "docx", "png"],
        }

    async def start(self, account: Account, body: MessageInput) -> dict:
        """复用同一提交号和同一首条消息，附件按原生会话规则绑定。"""
        require_office(account)
        target = await self.models.check_configuration(account)
        await asyncio.to_thread(self.previews.command)
        if body.selections or body.runtimeOptions:
            raise DomainError(422, "创作入口不接受运行参数")
        agent = (await self.resources.initialize_office_chat(account, self.package))["creator"]
        bundle = await self.resources.published_bundle(account, agent)
        await self.resources.validate_product_binding(account, self.package, bundle)
        tools = bundle.get("tools")
        if (
            not isinstance(tools, list)
            or len(tools) != len(TOOLS)
            or {object_value(object_value(t).get("implementation")).get("toolId") for t in tools}
            != TOOLS
        ):
            raise DomainError(409, "办公创作工具配置已变化")
        devices = self.conversations.devices
        await devices.ensure_native(account.user_id)
        await self.conversations.projects.ensure_native(account.user_id)
        connector, project = devices.native_ids(account.user_id)
        return await self.conversations.create(
            account,
            CreateSessionInput(
                connectorId=connector,
                projectId=project,
                clientMessageId=body.clientMessageId,
                text=body.text,
                attachments=body.attachments,
                agentDefinitionId=agent,
            ),
            product="office",
            purpose=target.purpose(OFFICE_PACKAGE),
        )
