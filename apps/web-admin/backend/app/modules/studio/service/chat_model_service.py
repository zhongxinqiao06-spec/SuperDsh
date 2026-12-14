"""对话创作仅匹配部署核实过的 Flash 身份。调用方不得从用户指令或模型输出指定目标。"""

from dataclasses import dataclass

from app.infrastructure.errors import DomainError
from app.modules.identity.entity.bo.models import Account
from app.modules.identity.entity.bo.product_roles import Product
from app.modules.models.entity.vo.model_vo import CapabilityBinding
from app.modules.models.service.configuration_service import ConfigurationService
from app.modules.runtime.service.ports import RuntimeRunner
from app.modules.runtime.service.runtime import RuntimeService
from app.modules.skills.service.binding_service import object_value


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
    """仅查询当前产品的目录与会话。既不切换默认模型，也不发起模型生成。"""

    def __init__(
        self,
        configurations: ConfigurationService,
        runtime: RuntimeRunner | RuntimeService,
        target: FlashTarget,
        product: Product = "entertainment",
    ) -> None:
        self.product = product
        self.configurations = configurations
        self.runtime = runtime
        self.target = target

    async def check_configuration(self, account: Account) -> None:
        """检查已授权平台修订。查询资格时无需启动用户 DSH。"""
        catalog = await self.configurations.catalog(account, self.product)
        entries = catalog.get("configurations")
        target = self.target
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

    async def select(self, account: Account, *, current: str | None = None) -> str:
        """用于构造首发 selections.model 或验证已观察到的实际值。"""
        await self.check_configuration(account)
        runtime_catalog = await self.runtime.call(
            account.user_id, "catalog.listModels", {"_starbridgeProduct": self.product}
        )
        return _selection(runtime_catalog, self.target, current)

    async def require_current(self, account: Account, session_id: str) -> str:
        """仅在宿主确认会话归属后调用，禁止用缺失的会话选择触发默认回退。"""
        raw = object_value(
            await self.runtime.call(account.user_id, "session.getState", {"sessionId": session_id})
        )
        state = object_value(raw.get("state", raw))
        current = object_value(state.get("selections")).get("model")
        if state.get("sessionId") != session_id or not isinstance(current, str) or not current:
            raise DomainError(409, "无法核实本次创作会话的实际模型")
        return await self.select(account, current=current)
