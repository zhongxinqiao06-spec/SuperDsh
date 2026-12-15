"""内置智能体的产品发布版本。只投放可公开的文案，工具身份、授权和凭据始终属于使用者。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from app.infrastructure.errors import DomainError
from app.modules.identity.entity.bo.models import Account
from app.modules.resources.entity.bo.product_scope import resource_product
from app.modules.resources.entity.bo.resources import Resource
from app.modules.resources.service.ports import ResourceTransaction

Row = dict[str, object]
_FIELDS = {
    "agent": ("instructions", "inputRequirements", "outputExamples", "recommendedPrompts"),
    "skill": ("instructions",),
    "tool": (),
}


def _draft_fields(release: Resource | None, key: str, row: Row, kind: str) -> Row:
    """其他管理员新建的本地副本不能盖掉最新下发文案。保留发布后刚编辑、尚待发布的技能和工具。"""
    if not release or not release.payload.get("active"):
        return {}
    entries = release.payload.get("entries")
    fields = entries.get(key) if isinstance(entries, dict) else None
    if not isinstance(fields, dict):
        return {}
    updated = row.get("updatedAt")
    if (
        kind != "agent"
        and row.get("version") != 1
        and isinstance(updated, str)
        and release.updated_at
        and datetime.fromisoformat(updated) > release.updated_at
    ):
        return {}
    return {k: fields[k] for k in ("name", "description", *_FIELDS[kind]) if k in fields}


@dataclass(frozen=True)
class Preset:
    """只认应用装配时注册的资源包和账号下的确定性身份。"""

    package: str
    key: str
    definitions: dict[str, Row]
    permissions: frozenset[str]
    available: Callable[[], Awaitable[bool]] | None

    def identifier(self, owner: str, key: str) -> str:
        return str(uuid5(NAMESPACE_URL, f"{owner}:{self.package}:{key}"))

    @property
    def release_id(self) -> str:
        # 发布记录不属于任何会话资源图。使用资源库的版本表，在保存智能体的同一事务内写入。
        return str(uuid5(NAMESPACE_URL, f"platform/presets/{self.package}/{self.key}"))

    async def capture(
        self, tx: ResourceTransaction, agent: Resource, current: Resource | None
    ) -> dict[str, Row]:
        """固定整套已审查的依赖，只复制文案，禁止经预置包向他人账户下发脚本或私有资源。"""
        owner = agent.owner_id
        for field in ("knowledgeBaseIds", "knowledgeAssetIds", "templateAssetIds"):
            if agent.payload.get(field):
                raise DomainError(422, "产品预置不支持下发个人知识库或资产，请使用独立智能体")
        contents: dict[str, Row] = {}
        for key, spec in self.definitions.items():
            item = agent if key == self.key else await tx.get(self.identifier(owner, key))
            if (
                not item
                or item.kind != spec["kind"]
                or item.owner_id != owner
                or item.deleted
                or not item.enabled
                or item.payload.get("product") != "entertainment"
            ):
                raise DomainError(409, "预置资源不可用，请检查权限、工具版本和启用状态")
            for field in ("toolIds", "skillIds", "requiredToolIds"):
                refs, expected = item.payload.get(field, []), spec.get(field, [])
                if (
                    not isinstance(refs, list)
                    or not isinstance(expected, list)
                    or set(refs) != {self.identifier(owner, name) for name in expected}
                ):
                    raise DomainError(
                        422, "预置智能体须保留原有工具与技能依赖，自定义组合请另建智能体"
                    )
            if item.kind == "tool":
                actual, intended = item.payload.get("implementation"), spec.get("implementation")
                if (
                    not isinstance(actual, dict)
                    or not isinstance(intended, dict)
                    or any(
                        actual.get(field) != intended.get(field) for field in ("sourceId", "toolId")
                    )
                ):
                    raise DomainError(422, "工具来源与预置包不一致，无法下发")
            contents[key] = {
                "name": item.name,
                "description": item.description,
                **{
                    field: item.payload[field]
                    for field in _FIELDS[item.kind]
                    if field in item.payload
                },
            }
            if item.kind != "agent":
                meta: Row = {
                    "version": item.version,
                    "updatedAt": item.updated_at.isoformat() if item.updated_at else None,
                }
                contents[key].update(_draft_fields(current, key, meta, item.kind))
        return contents

    async def publish(self, tx: ResourceTransaction, agent: Resource, expected: int) -> None:
        """调用者已持有资源图锁，个人编辑版本与跨管理员发布版本需分别匹配。"""
        current = await tx.get(self.release_id)
        revision = current.version if current else 0
        if expected != revision:
            raise DomainError(409, "其他管理员已更新此预置，请刷新后核对", "revision_conflict")
        payload: Row = {
            "active": agent.published,
            "entries": await self.capture(tx, agent, current) if agent.published else {},
        }
        if current and current.payload == payload:
            return
        now = datetime.now(UTC)
        release = Resource(
            self.release_id,
            "preset_release",
            agent.owner_id,
            self.package,
            "",
            True,
            False,
            revision + 1,
            payload,
            created_at=current.created_at if current else now,
            updated_at=now,
        )
        await tx.save(release, payload)

    async def apply(
        self, tx: ResourceTransaction, agent: Resource, snapshots: list[Row], revision: int | None
    ) -> tuple[Resource, list[Row]]:
        """按新会话选定版本，延迟首发也使用原修订。继承各用户独立的 ID、工具设置与执行版本。"""
        if revision is None:
            current = await tx.get(self.release_id)
            if not current:
                return agent, snapshots
            revision, payload = current.version, current.payload
        elif revision == 0:
            return agent, snapshots
        else:
            pinned = await tx.snapshot(self.release_id, revision)
            if pinned is None:
                raise DomainError(409, "会话的预置发布版本不存在，请重新核对此会话")
            payload = pinned
        if not payload.get("active"):
            return agent, snapshots
        entries = payload.get("entries")
        if not isinstance(entries, dict):
            raise DomainError(409, "产品预置发布记录无效")
        by_id = {self.identifier(agent.owner_id, key): key for key in self.definitions}
        for snapshot in snapshots:
            key = by_id.get(str(snapshot["id"]))
            if key is None or snapshot.get("resourceOwnerId") != agent.owner_id:
                continue
            if snapshot["kind"] != self.definitions[key]["kind"]:
                raise DomainError(409, "产品预置资源类型已变化")
            fields = entries.get(key)
            if isinstance(fields, dict):
                for field in ("name", "description", *_FIELDS[str(snapshot["kind"])]):
                    if field in fields:
                        snapshot[field] = fields[field]
            if key == self.key:
                snapshot["presetRevision"] = revision
                agent = replace(
                    agent,
                    name=str(snapshot["name"]),
                    description=str(snapshot["description"]),
                    payload={
                        **agent.payload,
                        **{k: snapshot[k] for k in _FIELDS["agent"] if k in snapshot},
                        "presetRevision": revision,
                    },
                )
        return agent, snapshots


class ProductPresets:
    """同一管理入口中的多个内置定义，按产品权限授权，普通账号无发布入口。"""

    def __init__(self) -> None:
        self._registered: dict[str, Preset] = {}

    def register(
        self,
        package: Row,
        key: str,
        manifest: Row,
        *,
        available: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        resources, descriptors = package["resources"], manifest["tools"]
        if not isinstance(resources, list) or not isinstance(descriptors, list):
            raise RuntimeError("预置智能体资源包无效")
        permissions = frozenset(p for tool in descriptors for p in tool.get("permissions", []))
        spec = Preset(
            str(package["id"]), key, {r["key"]: r for r in resources}, permissions, available
        )
        if spec.definitions[key]["kind"] != "agent":
            raise RuntimeError("预置智能体缺少定义")
        self._registered[key] = spec

    def packages_for(self, account: Account) -> list[Row]:
        """不同预置分别检查声明所需的权限，缺少新能力不影响已有配置。"""
        return [
            {"id": spec.package, "resources": list(spec.definitions.values())}
            for spec in self._registered.values()
            if spec.permissions.issubset(account.permissions)
        ]

    def find(self, owner: str, identifier: str) -> Preset | None:
        return next(
            (
                item
                for item in self._registered.values()
                if item.identifier(owner, item.key) == identifier
            ),
            None,
        )

    @staticmethod
    def can_publish(account: Account) -> bool:
        return resource_product(account) == "entertainment" and account.can_manage_product(
            "entertainment", "resources"
        )

    async def availability(self, account: Account, kind: str) -> dict[str, bool]:
        """在资源事务之外查询当前默认模型，避免持有资源图锁时再占用数据库连接。"""
        if kind != "agent" or resource_product(account) != "entertainment":
            return {}
        return {
            key: await spec.available()
            for key, spec in self._registered.items()
            if spec.available is not None
        }

    async def describe(
        self,
        tx: ResourceTransaction,
        account: Account,
        rows: list[Row],
        kind: str,
        availability: dict[str, bool],
    ) -> None:
        """只在管理目录标注平台下发范围和发布版本，不把管理权限写入资源或会话。"""
        if not rows or kind not in _FIELDS or resource_product(account) != "entertainment":
            return
        indexed = {row["id"]: row for row in rows}
        for spec in self._registered.values():
            release = await tx.get(spec.release_id)
            for key, item in spec.definitions.items():
                row = indexed.get(spec.identifier(account.user_id, key))
                if not row or item["kind"] != kind:
                    continue
                if self.can_publish(account):
                    row.update(_draft_fields(release, key, row, kind))
                if kind != "agent":
                    continue
                if release and self.can_publish(account):
                    row["published"] = bool(release.payload.get("active"))
                row["preset"] = {
                    "kind": spec.key,
                    "scope": "platform" if self.can_publish(account) else "personal",
                    "revision": release.version if release else 0,
                    "active": bool(release and release.payload.get("active")),
                    "runtimeAvailable": availability.get(spec.key, True),
                }

    async def save(
        self, tx: ResourceTransaction, account: Account, agent: Resource, revision: int | None
    ) -> None:
        spec = self.find(account.user_id, agent.id)
        if spec and self.can_publish(account):
            await spec.publish(tx, agent, revision if revision is not None else 0)
        elif revision is not None:
            raise DomainError(403, "仅娱乐资源管理员可发布已登记的产品预置")
