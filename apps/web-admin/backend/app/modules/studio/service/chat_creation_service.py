"""对话创作专属入口。复用原生会话的用途、幂等收据和绑定，试稿不建作品。"""

from dataclasses import asdict
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, PositiveInt, ValidationError

from app.infrastructure.errors import DomainError
from app.modules.conversations.entity.vo.conversation_dto import CreateSessionInput
from app.modules.conversations.service.conversation_service import ConversationService
from app.modules.extensions.service.extension_service import ExtensionService
from app.modules.identity.entity.bo.models import Account
from app.modules.models.service.configuration_service import ConfigurationService
from app.modules.resources.service.resources import ResourceService
from app.modules.runtime.service.runtime import RuntimeService
from app.modules.skills.service.binding_service import (
    AgentBindingService,
    engine_tool,
    object_value,
)
from app.modules.skills.service.evidence import EvidenceService
from app.modules.skills.service.runs import stable_hash
from app.modules.skills.service.tool_execution_service import ToolExecutionService
from app.modules.studio.service.chat_model_service import ChatModelService, FlashTarget
from app.modules.studio.service.chat_render_service import ChatRenderService, render_view
from app.modules.studio.service.chat_tool_service import (
    CHAT_AGENT_KEY,
    load_chat_package,
    register_chat_tools,
)
from app.modules.studio.service.chat_work_service import ChatWorkService
from app.workers.processes import ProcessWorkers


class _Target(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    connectionId: str
    connectionRevision: PositiveInt
    configurationId: str
    configurationRevision: PositiveInt
    modelId: str


def load_chat_target(data_dir: Path) -> FlashTarget | None:
    """按部署显式开通。仅保存公开身份，未部署时完全不注册新扩展。"""
    path = data_dir / "config" / "studio-chat.json"
    if not path.is_file():
        return None
    try:
        config = _Target.model_validate_json(path.read_bytes())
        return FlashTarget(
            config.connectionId,
            config.connectionRevision,
            config.configurationId,
            config.configurationRevision,
            config.modelId,
        )
    except (ValueError, ValidationError, OSError):
        raise RuntimeError("对话创作配置无效，请核对平台连接和模型修订") from None


def _require(account: Account) -> None:
    for key in (
        "products.entertainment",
        "sessions.run",
        "sessions.read",
        "studio.projects.read",
        "studio.projects.write",
        "files.read",
        "models.use",
    ):
        account.require(key)


class ChatCreationService:
    """沿用持久会话身份，独立用途与模型修订在会话创建时原子固定。"""

    def __init__(
        self,
        target: FlashTarget,
        runtime: RuntimeService,
        configurations: ConfigurationService,
        conversations: ConversationService,
        resources: ResourceService,
        extensions: ExtensionService,
        bindings: AgentBindingService,
        evidence: EvidenceService,
        workers: ProcessWorkers,
        works: ChatWorkService,
        execution: ToolExecutionService,
    ) -> None:
        self.works, self.execution = works, execution
        self.renders = ChatRenderService(self)
        self.conversations = conversations
        self.resources = resources
        self.runtime = runtime
        self.models = ChatModelService(configurations, runtime, target)
        self.package = load_chat_package()
        self.purpose = str(self.package["id"]) + ":" + stable_hash(asdict(target))
        self.tools = register_chat_tools(
            extensions,
            bindings,
            evidence,
            workers,
            self.authorize,
            self.models,
            allowed_operations=frozenset(
                {
                    "studio_chat_media",
                    "studio_chat_inspect",
                    "studio_chat_draft",
                    "studio_chat_draw",
                    "studio_chat_review",
                    "studio_chat_repair",
                    "studio_chat_scene",
                    "studio_chat_video",
                    "studio_chat_interaction",
                }
            ),
        )

    def _owns_creator(self, account: Account, binding: dict[str, object]) -> bool:
        expected = uuid5(NAMESPACE_URL, f"{account.user_id}:{CHAT_AGENT_KEY}")
        return object_value(binding.get("definition")).get("id") == str(expected)

    @staticmethod
    def _contains_extension(binding: dict[str, object]) -> bool:
        tools = binding.get("tools")
        return isinstance(tools, list) and any(
            object_value(object_value(t).get("implementation")).get("sourceId")
            == "starbridge.studio-chat"
            for t in tools
        )

    async def policy(
        self,
        account: Account,
        purpose: str,
        sid: str,
        action: str,
        binding: dict[str, object],
        params: dict[str, object],
    ) -> None:
        """通用入口也执行相同校验。首次显式指定选择，后续只接受引擎真实选择。"""
        if not purpose:
            if (
                self._owns_creator(account, binding)
                or self._contains_extension(binding)
                or (
                    action == "rebind"
                    and (self._owns_creator(account, params) or self._contains_extension(params))
                )
            ):
                raise DomainError(403, "请从对话创作专属入口发起")
            return
        _require(account)
        if purpose != self.purpose or not self._owns_creator(account, binding):
            raise DomainError(409, "创作会话用途或绑定已变化")
        if action == "create":
            return
        if action not in {"start", "message", "notice"} or params.get("runtimeOptions"):
            raise DomainError(409, "对话创作不允许变更运行参数或智能体")
        selection = (
            await self.models.select(account)
            if action == "start"
            else await self.models.require_current(account, sid)
        )
        supplied = params.get("selections", {})
        if supplied != {} and supplied != {"model": selection}:
            raise DomainError(409, "请使用已核实的创作模型")
        if action != "notice":
            await self.works.touch(account, sid, str(params.get("content", "")))
            params["selections"] = {"model": selection}

    async def capabilities(self, account: Account) -> dict[str, object]:
        """资格检查不创建资源、会话或运行端。"""
        _require(account)
        await self.models.check_configuration(account)
        return {
            "enabled": True,
            "modelId": self.models.target.model_id,
            "outputs": ["png-preview", "scene", "video", "interaction"],
            "delivery": "files.write" in account.permissions,
        }

    async def create(self, account: Account, key: str) -> dict[str, object]:
        """预置包按当前用户幂等初始化，不创建导演工程、不覆盖已有资源。"""
        await self.capabilities(account)
        agent = (await self.resources.initialize_product(account, self.package))["creator"]
        bundle = await self.resources.published_bundle(account, agent)
        await self.resources.validate_product_binding(account, self.package, bundle)
        devices = self.conversations.devices
        await devices.ensure_native(account.user_id)
        await self.conversations.projects.ensure_native(account.user_id)
        connector, workspace = devices.native_ids(account.user_id)
        result = await self.conversations.create(
            account,
            CreateSessionInput(
                connectorId=connector,
                projectId=workspace,
                title="对话创作",
                clientMessageId="studio-chat-" + key,
                agentDefinitionId=agent,
            ),
            start=False,
            product="entertainment",
            purpose=self.purpose,
        )
        sid = str(object_value(result["session"])["id"])
        await self._thread(account, sid)
        await self.works.register(account, sid)
        return {"threadId": sid, "sessionId": sid, "agentDefinitionId": agent}

    async def detail(self, account: Account, sid: str) -> dict:
        """候选只认本人冻结工具的成功回执，排除裁片、联系表和模型声称的链接。"""
        bundle = await self._thread(account, sid)
        result = await self.works.detail(account, sid, work=False)
        items: dict[str, dict] = {}
        stages: dict[str, str] = {}
        if bundle.get("bindingId"):
            binding = await self.tools.bindings.frozen(account, sid)
            names = {x["id"]: x.get("logicalId") for x in binding.snapshots}
            # 运行时工具名每次绑定都不同。仅投影已授权创作阶段，不下发快照或工具参数。
            allowed = self.tools.allowed_operations or frozenset()
            for item in binding.snapshots:
                operation = object_value(item.get("implementation")).get("toolId")
                if item["kind"] == "tool" and isinstance(operation, str) and operation in allowed:
                    stages[engine_tool(binding.id, str(item["id"]))] = operation.removeprefix(
                        "studio_chat_"
                    )
            for row in await self.execution.completed_outputs(account, binding):
                data = object_value(row["output"])
                ref = str(data.get("ref", ""))
                if not ref.startswith(("image_", "video_", "interaction_")):
                    continue
                name = str(names.get(str(row["tool"]), ""))
                kind = {
                    "studio_chat_draw": "image",
                    "studio_chat_repair": "image",
                    "studio_chat_scene": "scene",
                    "studio_chat_video": "video",
                    "studio_chat_interaction": "interaction",
                }.get(name)
                if kind and data.get("candidate") is True:
                    if not ref.startswith(("image" if kind == "scene" else kind) + "_"):
                        continue
                    items[ref] = {
                        k: data.get(k)
                        for k in (
                            "ref",
                            "sha256",
                            "width",
                            "height",
                            "parentRef",
                            "frames",
                            "fps",
                            "views",
                            "hasVideo",
                            "movieRef",
                        )
                    }
                    items[ref].update(kind=kind, created=row["time"], checked=None)
                if (
                    name == "studio_chat_review"
                    and ref in items
                    and data.get("sha256") == items[ref]["sha256"]
                ):
                    items[ref]["checked"] = (
                        data.get("passed") is True and data.get("sourceReopened") is True
                    )
                    issues = data.get("issues")
                    if isinstance(issues, list):
                        items[ref]["issues"] = [code for code in issues if isinstance(code, str)][
                            :20
                        ]
        jobs = await self.renders.rows(account, sid, str(bundle.get("bindingId") or ""))
        for job in reversed(jobs):
            if job.state == "ready":
                card = job.payload["candidate"]
                # 完全相同的渲染可得到相同摘要。重做后的候选须继承最新制作的基准版本。
                if card["ref"] not in items or "renderId" in items[card["ref"]]:
                    items[card["ref"]] = {
                        **card,
                        "created": job.updated.isoformat(),
                        "renderId": job.id,
                        "baseRevision": job.payload["baseRevision"],
                    }
        return {
            **result,
            "toolStages": stages,
            "candidates": list(items.values()),
            "renders": [render_view(job) for job in jobs],
        }

    async def media(self, account: Account, sid: str, ref: str, role: str) -> tuple[bytes, str]:
        """视频和漫游只读取本人的已完成候选，不允许直接请求路径或任意 HTML。"""
        detail = await self.detail(account, sid)
        candidate = next((row for row in detail["candidates"] if row["ref"] == ref), None)
        if not candidate:
            raise DomainError(404, "未找到本次对话的候选")
        binding = await self.tools.bindings.frozen(account, sid)
        return await self.tools.media(account, sid, binding.id, candidate, role)

    async def _thread(self, account: Account, sid: str) -> dict[str, object]:
        _require(account)
        row = await self.conversations.own(account, sid, "sessions.run")
        binding = row.agent_binding or {}
        if (
            row.source.get("product") != "entertainment"
            or row.source.get("purpose") != self.purpose
            or not self._owns_creator(account, binding)
        ):
            raise DomainError(404, "找不到本人的对话创作会话")
        if row.archived or not row.takeover:
            raise DomainError(409, "该对话已归档或只读")
        return binding

    async def authorize(self, account: Account, sid: str, binding_id: str) -> None:
        """候选读取和工具执行前后都重新读取线程与冻结绑定。"""
        if not binding_id or (await self._thread(account, sid)).get("bindingId") != binding_id:
            raise DomainError(409, "对话创作绑定已变化")

    async def runtime_state(self, account: Account, sid: str, prepare: bool) -> dict[str, object]:
        """准备过程异步返回，运行后验证模型目录，失败不自动换模型。"""
        await self._thread(account, sid)
        await self.models.check_configuration(account)
        state = await (
            self.runtime.prepare(account.user_id) if prepare else self.runtime.view(account.user_id)
        )
        if state.get("status") == "running":
            await self.models.select(account)
        return {"agent": state}

    async def preview(self, account: Account, sid: str, ref: str) -> bytes:
        """只返回本人线程的候选 PNG，文件路径、源稿及原附件均不可用。"""
        binding = await self._thread(account, sid)
        return await self.tools.preview(account, sid, str(binding.get("bindingId") or ""), ref)
