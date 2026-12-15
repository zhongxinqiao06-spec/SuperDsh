"""对话创作基础层。仅由产品显式装配，不能从工具参数决定用户、模型或会话。"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid5

from app.infrastructure.errors import DomainError
from app.modules.extensions.service.extension_service import ExtensionService
from app.modules.identity.entity.bo.models import Account
from app.modules.resources.entity.bo.resources import Binding
from app.modules.skills.service.binding_service import (
    AgentBindingService,
    engine_tool,
    object_value,
)
from app.modules.skills.service.evidence import EvidenceService
from app.modules.skills.service.runs import stable_hash
from app.modules.skills.service.tool_execution_service import DraftInputRejected
from app.modules.studio.service.chat_model_service import ChatModelService
from app.modules.studio.service.chat_preset import ChatPreset, entry_defaults
from app.workers.processes import ProcessWorkers
from toolkits.studio_chat.media_decode import MAX_BYTES
from toolkits.studio_chat.worker import perform
from toolkits.studio_chat.workspace import Workspace

_RESOURCES = Path(__file__).resolve().parents[4] / "resources"
CHAT_AGENT_KEY = "studio-chat-creation:creator"
# 只有同一请求内的交付服务可调用正式动作。模型参数和普通消息不能构造此授权。
delivery_scope: ContextVar[tuple[str, str, str] | None] = ContextVar("delivery_scope", default=None)
AuthorizeSession = Callable[[Account, str, str], Awaitable[str]]


def _manifest() -> dict[str, object]:
    return json.loads((_RESOURCES / "extensions/builtin-studio-chat.json").read_text("utf-8"))


def load_chat_package(*, for_creation: bool = False) -> dict[str, object]:
    """完整能力包保留原有定义。对话入口首次安装时使用可在后台维护的精简正文。"""
    manifest = _manifest()
    package = json.loads((_RESOURCES / "studio-chat-package.json").read_text("utf-8"))
    for item in package["resources"]:
        if item["kind"] == "tool":
            item["implementation"]["version"] = manifest["version"]
        elif for_creation:
            item.update(entry_defaults(item["key"]))
    return package


def _check_binding(
    account: Account,
    binding: Binding,
    allowed: dict[str, tuple[str, str]],
    tool: str | None = None,
    resource_id: str | None = None,
) -> None:
    """仅接受本账号产品包的确定性资源组合，禁止其他助手仅靠同名工具复用。"""
    snapshots = binding.snapshots
    # 旧会话没有编程工具，不给冻结快照补权限。只接受完整的旧清单或新清单。
    program_key = "studio-chat-creation:studio_chat_program"
    if len(snapshots) + 1 == len(allowed) and program_key in allowed:
        allowed = {key: value for key, value in allowed.items() if key != program_key}
    if binding.owner_id != account.user_id or len(snapshots) != len(allowed):
        raise DomainError(403, "对话创作绑定不匹配")
    expected = {
        str(uuid5(NAMESPACE_URL, account.user_id + ":" + key)): spec
        for key, spec in allowed.items()
    }
    matched = False
    for item in snapshots:
        identifier = str(item["id"])
        spec = expected.pop(identifier, None)
        if (
            item.get("product") != "entertainment"
            or item.get("resourceOwnerId") != account.user_id
            or not spec
            or spec[0] != item["kind"]
        ):
            raise DomainError(403, "当前会话未获准使用对话创作资源")
        if item["kind"] == "tool":
            implementation = object_value(item.get("implementation"))
            if (
                implementation.get("sourceId") != "starbridge.studio-chat"
                or implementation.get("toolId") != spec[1]
            ):
                raise DomainError(403, "对话创作工具来源不匹配")
            if identifier == resource_id and implementation.get("toolId") == tool:
                matched = True
    if (tool is not None or resource_id is not None) and not matched:
        raise DomainError(403, "对话创作工具与冻结绑定不匹配")


def _input_refs(tool: str, arguments: dict[str, object]) -> set[str]:
    """只取工具契约中的图片引用，绝不从提示文本、图层或输入路径发现文件。"""
    if tool == "studio_chat_media":
        return {"file:" + str(arguments["attachmentId"])}
    refs = [arguments.get(key) for key in ("ref", "otherRef", "sourceRef")]
    sheet = arguments.get("refs")
    if isinstance(sheet, list):
        refs.extend(sheet)
    return {ref for ref in refs if isinstance(ref, str) and ref.startswith("file:")}


class ChatToolService:
    """跨模块只用公开服务。宿主须提供会话归属检查和核实过的目标模型，缺省不注册。"""

    def __init__(
        self,
        bindings: AgentBindingService,
        evidence: EvidenceService,
        workers: ProcessWorkers,
        authorize_session: AuthorizeSession,
        models: ChatModelService,
        allowed_operations: frozenset[str] | None = None,
    ) -> None:
        self.allowed_operations = allowed_operations
        self.bindings = bindings
        self.evidence = evidence
        self.workers = workers
        self.authorize_session = authorize_session
        self.models = models
        package = load_chat_package()
        items = package["resources"]
        if not isinstance(items, list):
            raise RuntimeError("对话创作资源包无效")
        self._preset = ChatPreset(str(package["id"]), items)
        self.allowed = {
            str(package["id"]) + ":" + item["key"]: (
                item["kind"],
                item["implementation"]["toolId"] if item["kind"] == "tool" else "",
            )
            for item in items
            if item.get("enabled", True)
        }

    async def preset_for(self, account: Account, binding: Binding) -> Binding:
        """校验完整快照后，向 DSH 仅投放当前阶段允许的工具及依赖齐备的技能。"""
        expected = str(uuid5(NAMESPACE_URL, f"{account.user_id}:{CHAT_AGENT_KEY}"))
        if not any(
            item.get("id") == expected
            or object_value(item.get("implementation")).get("sourceId") == "starbridge.studio-chat"
            for item in binding.snapshots
        ):
            return binding
        purpose = await self.authorize_session(account, binding.session_id, binding.id)
        _check_binding(account, binding, self.allowed)
        if self.allowed_operations is None:
            return binding
        preset = self._preset.project(binding, self.allowed_operations)
        # 仅用本次真实投放的工具标记创作请求。旧会话没有 program 时仍以 draft 识别。
        # 工具名称映射由绑定安装器统一写入预设，避免在主指令里重复或使用旧映射。
        names = {
            str(item["logicalId"]): engine_tool(binding.id, str(item["id"]))
            for item in preset.snapshots
            if item["kind"] == "tool"
        }
        marker = names.get("studio_chat_program") or names.get("studio_chat_draft")
        if marker:
            target = await self.models.check_configuration(account, purpose=purpose)
            self.models.register_program(account.user_id, marker, target)
        return preset

    async def history(self, account: Account, session_id: str, binding_id: str) -> Binding:
        """查看旧产出仍需核对本人的创作包、工具来源和原绑定，不加载执行器。"""
        binding = await self.bindings.history(account, session_id)
        if not binding_id or binding.id != binding_id:
            raise DomainError(409, "创作会话已换绑，请重新核对")
        _check_binding(account, binding, self.allowed)
        return binding

    async def _scope(
        self,
        account: Account,
        session_id: str,
        binding_id: str,
        tool: str | None = None,
        resource_id: str | None = None,
        *,
        history: bool = False,
    ) -> tuple[Binding, Path, str, str]:
        account.require("products.entertainment")
        account.require("studio.projects.read")
        account.require("files.read")
        purpose = await self.authorize_session(account, session_id, binding_id)
        if history and tool is None and resource_id is None:
            binding = await self.history(account, session_id, binding_id)
        else:
            binding = await self.bindings.frozen(account, session_id)
            if binding.id != binding_id or binding.session_id != session_id:
                raise DomainError(409, "创作会话已换绑，请重新核对")
            _check_binding(account, binding, self.allowed, tool, resource_id)
        root = self.evidence.object_root / account.user_id
        if root.resolve() != root or root.parent != self.evidence.object_root:
            raise DomainError(403, "用户文件目录无效")
        return binding, root, stable_hash([account.user_id, session_id, binding_id]), purpose

    async def workspace(self, account: Account, session_id: str, binding_id: str) -> Workspace:
        """仅向受管的本地制作流程返回当前冻结绑定所属工作区。"""
        _, root, scope, _ = await self._scope(account, session_id, binding_id)
        return Workspace(root, scope)

    async def preview(self, account: Account, session_id: str, binding_id: str, ref: str) -> bytes:
        """供产品服务读取当前会话的候选、对照稿与裁片。预览不产生正式文件记录。"""
        _, root, scope, _ = await self._scope(account, session_id, binding_id, history=True)
        data = await asyncio.to_thread(Workspace(root, scope).preview, ref)
        await self.authorize_session(account, session_id, binding_id)
        return data

    async def media(
        self, account: Account, session_id: str, binding_id: str, candidate: dict, role: str
    ) -> tuple[bytes, str]:
        """读取前后复核当前会话的实际绑定。"""
        from app.modules.studio.service.chat_media import candidate_media

        _, root, scope, _ = await self._scope(account, session_id, binding_id, history=True)
        data = await asyncio.to_thread(candidate_media, Workspace(root, scope), candidate, role)
        await self.authorize_session(account, session_id, binding_id)
        return data

    async def _require_review(
        self,
        account: Account,
        binding: Binding,
        arguments: dict[str, object],
        context: dict[str, object],
    ) -> None:
        """仅使用同一技能修订里的真实复核回执，拒绝跳过阶段或中途换稿。"""
        run_id = context.get("skillRunId")
        if not isinstance(run_id, str):
            raise DomainError(409, "请先启动交付技能并复核候选")
        run = await self.evidence.skills.read(account, run_id)
        review = object_value(object_value(run.outputs.get("inspect")).get("structuredContent"))
        if (
            run.binding_id != binding.id
            or run.session_id != binding.session_id
            or run.revision != context.get("skillRevision")
            or object_value(context.get("currentStage")).get("kind") != context.get("phase")
            or review.get("passed") is not True
            or review.get("sourceReopened") is not True
            or review.get("ref") != arguments.get("ref")
            or review.get("sha256") != arguments.get("sha256")
        ):
            raise DomainError(409, "未通过本轮复核或已更换候选，请重新核对")

    async def execute(
        self,
        account: Account,
        tool: str,
        arguments: dict[str, object],
        settings: dict[str, object],
        context: dict[str, object],
    ) -> dict[str, object]:
        """每次验证绑定、原批准和附件。计算与文件解码留给既有 CPU 工作进程。"""
        session_id = str(context.get("sessionId", ""))
        binding_id = str(context.get("bindingId", ""))
        phase = context.get("phase")
        publish = tool == "studio_chat_publish"
        private_action = publish and delivery_scope.get() == (
            session_id,
            binding_id,
            str(arguments.get("ref")),
        )
        if (
            self.allowed_operations is not None
            and tool not in self.allowed_operations
            and not private_action
        ):
            raise DomainError(403, "当前工具尚未开放，请通过页面完成交付确认")
        if (
            not session_id
            or not binding_id
            or not context.get("receiptId")
            or phase not in (("prepare", "execute") if publish else ("inspect",))
        ):
            raise DomainError(403, "创作工具缺少可信执行上下文")
        account.require("studio.projects.write")
        account.require("sessions.run")
        if publish:
            account.require("files.write")
        binding, root, scope, purpose = await self._scope(
            account, session_id, binding_id, tool, str(context.get("toolResourceId"))
        )
        if publish:
            await self._require_review(account, binding, arguments, context)
        selection = await self.models.require_current(account, session_id, purpose=purpose)
        files = self.evidence.files
        if files is None:
            raise DomainError(503, "尚未装配创作文件服务")
        stage = self.workers.root
        await asyncio.to_thread(stage.mkdir, parents=True, exist_ok=True)
        with TemporaryDirectory(dir=stage) as temporary:
            paths: dict[str, str] = {}
            media_type = ""
            total = 0
            for ref in sorted(_input_refs(tool, arguments)):
                try:
                    content, info = await files.read_bound(
                        account, ref.removeprefix("file:"), "session", session_id
                    )
                except DomainError as exc:
                    # 在进入工作进程之前即已明确拒绝。保持跨会话文件和不存在的文件不可区分。
                    if exc.status == 404 and tool == "studio_chat_media":
                        raise DraftInputRejected(
                            422,
                            "请使用本轮上传回执中的 attachmentId，不能使用文件名、路径或摘要",
                            "studio_tool_arguments_invalid",
                        ) from None
                    raise
                total += len(content)
                if len(content) > MAX_BYTES or total > 3 * MAX_BYTES:
                    raise DomainError(413, "本次图片超出读取预算，请减少图片大小或数量")
                media_type = str(info["mediaType"])
                path = Path(temporary) / str(len(paths))
                await asyncio.to_thread(path.write_bytes, content)
                paths[ref] = str(path)
            try:
                result = await self.workers.submit(
                    perform,
                    {
                        "tool": tool,
                        "arguments": arguments,
                        "phase": phase,
                        "approval": context.get("authorizedPlanHash"),
                        "root": str(root),
                        "scope": scope,
                        "files": paths,
                        "mediaType": media_type,
                    },
                    timeout=53
                    if tool
                    in {
                        "studio_chat_video",
                        "studio_chat_program",
                        "studio_chat_interaction",
                        "studio_chat_scene",
                        "studio_chat_review",
                        "studio_chat_publish",
                    }
                    else 45,
                )
            except DomainError as error:
                # 仅转换本地试稿与取样的固定校验提示，严禁将中断或交付错误判作未执行。
                if (
                    tool
                    in {
                        "studio_chat_draft",
                        "studio_chat_inspect",
                        "studio_chat_draw",
                        "studio_chat_repair",
                        "studio_chat_scene",
                        "studio_chat_video",
                        "studio_chat_program",
                        "studio_chat_interaction",
                    }
                    and error.status == 422
                    and error.code == "studio_tool_arguments_invalid"
                ):
                    raise DraftInputRejected(422, error.detail, error.code) from None
                raise
        if purpose != await self.authorize_session(account, session_id, binding_id):
            raise DomainError(409, "制作期间会话用途发生变化")
        if selection != await self.models.require_current(account, session_id, purpose=purpose):
            raise DomainError(409, "制作期间会话模型发生变化，请重新核对候选")
        if "structuredContent" in result:
            return result
        return {"structuredContent": result}


def register_chat_tools(
    extensions: ExtensionService,
    bindings: AgentBindingService,
    evidence: EvidenceService,
    workers: ProcessWorkers,
    authorize_session: AuthorizeSession,
    models: ChatModelService,
    *,
    allowed_operations: frozenset[str] | None = None,
) -> ChatToolService:
    """在指定产品实例显式注册。调用方须验证当前线程、绑定及读写资格。"""
    service = ChatToolService(
        bindings, evidence, workers, authorize_session, models, allowed_operations
    )
    extensions.register_builtin(_manifest(), service.execute)
    return service
