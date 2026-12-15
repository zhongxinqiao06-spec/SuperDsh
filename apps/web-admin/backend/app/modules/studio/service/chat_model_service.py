"""对话创作从平台数据库核实 Flash 身份，用户指令和模型输出不能指定连接。"""

from collections import OrderedDict
from dataclasses import asdict, dataclass

from app.infrastructure.errors import DomainError
from app.modules.identity.entity.bo.models import Account
from app.modules.identity.entity.bo.product_roles import Product
from app.modules.models.entity.vo.model_vo import CapabilityBinding
from app.modules.models.service.configuration_service import ConfigurationService
from app.modules.runtime.service.ports import RuntimeRunner
from app.modules.runtime.service.runtime import RuntimeService
from app.modules.skills.service.binding_service import object_value
from app.modules.skills.service.runs import stable_hash

_FLASH_MODELS = frozenset({"deepseek-flash", "deepseek-v4-flash", "deepseek-v4.1-flash"})
_RECENT_BINDINGS = 8192
# 仅适用于正式 Flash 接口。省略时 high 档只给 64 Ki，思考与正文共享配额。
# https://api-docs.deepseek.com/api/create-chat-completion/
_FLASH_MAX_OUTPUT = 393_216


@dataclass(frozen=True)
class FlashTarget:
    """来自可信装配的目标，不使用名称猜测供应商版本。配置和连接任一升级均须重新核实。"""

    connection_id: str
    connection_revision: int
    configuration_id: str
    configuration_revision: int
    model_id: str

    def __post_init__(self) -> None:
        if not all(v.strip() for v in (self.connection_id, self.configuration_id, self.model_id)):
            raise ValueError("须指定已核实的 Flash 连接、配置和模型")
        if any(
            type(n) is not int or n < 1
            for n in (self.connection_revision, self.configuration_revision)
        ):
            raise ValueError("模型配置和连接修订必须为正整数")

    def purpose(self, package: str) -> str:
        """保持已创建会话的用途摘要兼容，不将连接、模型或密钥写入会话。"""
        return package + ":" + stable_hash(asdict(self))

    def matches(self, entry: dict[str, object]) -> bool:
        """匹配平台配置公开视图及其冻结快照。"""
        return (
            entry.get("id") == self.configuration_id
            and entry.get("revision") == self.configuration_revision
            and entry.get("connectionId") == self.connection_id
            and entry.get("modelId") == self.model_id
            and entry.get("capability") == "chat"
            and entry.get("enabled") is True
        )


def _selection(catalog: object, target: FlashTarget, current: str | None) -> str:
    """首发仅取唯一基础项，续用须证明实际选择仍唯一归属于同一模型，不能拼接标识。"""
    models = object_value(catalog).get("models")
    available: list[str] = []
    seen: set[str] = set()
    duplicate: set[str] = set()
    for raw in models if isinstance(models, list) else []:
        entry = object_value(raw)
        if entry.get("enabled") is not True:
            continue
        meta = object_value(entry.get("metadata"))
        approved = (
            meta.get("source") == "platform"
            and meta.get("providerId") == target.connection_id
            and meta.get("model") == target.model_id
        )
        variants = entry.get("reasoningItems")
        rows = [entry] + [
            object_value(item) for item in (variants if isinstance(variants, list) else [])
        ]
        for index, row in enumerate(rows):
            key = row.get("selectionId")
            if row.get("enabled") is not True or not isinstance(key, str) or not key.strip():
                continue
            if key in seen:
                duplicate.add(key)
            seen.add(key)
            if not approved:
                continue
            if current is None and (index or meta.get("reasoningEffort")):
                continue
            if current is None or key == current:
                available.append(key)
    if len(available) != 1 or available[0] in duplicate:
        raise DomainError(409, "当前目录无法唯一核实创作模型，请检查授权和实际选择")
    return available[0]


class ChatModelService:
    """核实创作模型身份，仅为已装配的创作工具集设置单次请求策略。"""

    def __init__(
        self,
        configurations: ConfigurationService,
        runtime: RuntimeRunner | RuntimeService,
        product: Product = "entertainment",
    ) -> None:
        self.product = product
        self.configurations = configurations
        self.runtime = runtime
        self._programs: OrderedDict[tuple[str, str], FlashTarget] = OrderedDict()

    async def _target(self, purpose: str = "") -> FlashTarget | None:
        """新建只取当前默认。旧会话按原摘要核对仍有效的精确修订，绝不换用新默认。"""
        entries = await self.configurations.chat_identities(self.product, default_only=not purpose)
        for entry in entries:
            target = FlashTarget(*entry)
            if target.model_id not in _FLASH_MODELS:
                continue
            if not purpose or target.purpose(purpose.partition(":")[0]) == purpose:
                return target
        if purpose:
            raise DomainError(409, "此对话使用的模型或连接已变更，请新建对话。历史内容已保留。")
        return None

    async def available(self) -> bool:
        """管理页仅显示产品是否具有合格的默认配置，用户授权在实际使用时另查。"""
        return await self._target() is not None

    def register_program(self, owner: str, name: str, target: FlashTarget) -> None:
        """只登记宿主为冻结绑定生成的工具名，不识别用户文字或助手名称。"""
        if not owner or not name:
            raise ValueError("创作绑定缺少所有者或工具名")
        # 每次提交均由宿主重装预设。只缓存绑定摘要、账号和公开模型身份，不持有会话内容或授权凭据。
        key = (owner, name)
        self._programs[key] = target
        self._programs.move_to_end(key)
        if len(self._programs) > _RECENT_BINDINGS:
            self._programs.popitem(last=False)

    def _bound_request(self, owner: str, tools: object) -> FlashTarget | None:
        if isinstance(tools, list):
            for tool in tools:
                if not isinstance(tool, dict) or tool.get("type") != "function":
                    continue
                name = object_value(tool.get("function")).get("name")
                if isinstance(name, str) and (owner, name) in self._programs:
                    self._programs.move_to_end((owner, name))
                    return self._programs[owner, name]
        return None

    def request_policy(
        self, owner: str, provider: str, protocol: str, body: dict[str, object]
    ) -> None:
        """只改原生 DSH 当前创作轮的 Flash 请求，不更改目录、账号默认项和其他产品。"""
        target = self._bound_request(owner, body.get("tools"))
        if (
            not target
            or self.product != "entertainment"
            or provider != target.connection_id
            or protocol != "openai-completions"
            or body.get("model") != target.model_id
            or not target.model_id.lower().startswith("deepseek-")
        ):
            return
        body["thinking"] = {"type": "enabled"}
        if body.get("reasoning_effort") != "max":
            body["reasoning_effort"] = "high"
        # 去掉适配器附带的短输出限制。其他部署别名的能力未知，沿用其接口默认值。
        body.pop("max_tokens", None)
        body.pop("max_completion_tokens", None)
        if target.model_id == "deepseek-flash":
            body["max_tokens"] = _FLASH_MAX_OUTPUT
        messages = body.get("messages")
        if isinstance(messages, list):
            # 历史非思考轮可能没有此字段。保留引擎回传的实际值，兼容补位仅限当前请求副本。
            body["messages"] = [
                {**row, "reasoning_content": ""}
                if isinstance(row, dict)
                and row.get("role") == "assistant"
                and row.get("tool_calls")
                and row.get("reasoning_content") is None
                else row
                for row in messages
            ]

    async def check_configuration(self, account: Account, *, purpose: str = "") -> FlashTarget:
        """按请求从数据库核准不可变身份，不在共享服务上缓存默认值。"""
        target = await self._target(purpose)
        if target is None:
            raise DomainError(404, "当前产品未配置可用的 Flash 对话模型", "chat_model_unavailable")
        catalog = await self.configurations.catalog(account, self.product)
        entries = catalog.get("configurations")
        if not isinstance(entries, list) or not any(
            target.matches(object_value(e)) for e in entries
        ):
            raise DomainError(403, "指定的创作模型未授权或配置已变化")
        binding = CapabilityBinding(
            configurationId=target.configuration_id,
            revision=target.configuration_revision,
            capability="chat",
        )
        # 只在服务内部核对公开身份，密钥不写入会话、工具参数、日志或执行收据。
        resolved = await self.configurations.resolve(account, binding, self.product)
        connection = object_value(resolved.get("connection"))
        if (
            not target.matches(object_value(resolved.get("configuration")))
            or connection.get("scope") != "platform"
            or connection.get("enabled") is not True
            or connection.get("credentialConfigured") is not True
            or connection.get("id") != target.connection_id
            or connection.get("revision") != target.connection_revision
        ):
            raise DomainError(409, "创作模型连接已变化，请重新核实")

        return target

    async def capability_target(self, account: Account) -> FlashTarget | None:
        """能力探测只将缺少默认配置映射成未开通，保留权限异常。"""
        try:
            return await self.check_configuration(account)
        except DomainError as error:
            if error.code == "chat_model_unavailable":
                return None
            raise

    async def verify_default(self, account: Account, purpose: str, package: str) -> None:
        """创建前复核默认值，避免装配资源期间的并发修改被当作新会话继续使用。"""
        target = await self.check_configuration(account)
        if target.purpose(package) != purpose:
            raise DomainError(409, "创作默认模型已变化，请重新创建对话")

    async def select(
        self, account: Account, *, purpose: str = "", current: str | None = None
    ) -> str:
        """用于构造首发 selections.model 或验证已观察到的实际值。"""
        target = await self.check_configuration(account, purpose=purpose)
        runtime_catalog = await self.runtime.call(
            account.user_id, "catalog.listModels", {"_starbridgeProduct": self.product}
        )
        return _selection(runtime_catalog, target, current)

    async def require_current(self, account: Account, session_id: str, *, purpose: str = "") -> str:
        """仅在宿主确认会话归属后调用，禁止用缺失的会话选择触发默认回退。"""
        raw = object_value(
            await self.runtime.call(account.user_id, "session.getState", {"sessionId": session_id})
        )
        state = object_value(raw.get("state", raw))
        current = object_value(state.get("selections")).get("model")
        if state.get("sessionId") != session_id or not isinstance(current, str) or not current:
            raise DomainError(409, "无法核实本次创作会话的实际模型")
        return await self.select(account, purpose=purpose, current=current)
