"""对话作品按账号和线程查找，写操作统一先锁主线再处理交付。"""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.errors import DomainError
from app.modules.studio.entity.do.chat_do import ChatDelivery, ChatThread
from app.modules.studio.entity.do.models import MediaJob


class ChatDao:
    """仅访问娱乐域的创作主线和交付版本。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def register(self, owner: str, sid: str, now: datetime) -> None:
        await self.session.execute(
            insert(ChatThread)
            .values(id=sid, owner=owner, title="新对话", updated=now)
            # 同一主线同时命中主键与联合归属唯一键时，两者均视作重放。
            .on_conflict_do_nothing()
        )

    async def thread(
        self, owner: str, identifier: str, *, work: bool = False, lock: bool = False
    ) -> ChatThread:
        field = ChatThread.work_id if work else ChatThread.id
        query = select(ChatThread).where(ChatThread.owner == owner, field == identifier)
        row = await self.session.scalar(query.with_for_update() if lock else query)
        if not row:
            raise DomainError(404, "未找到对话作品或草稿")
        return row

    async def renders(self, owner: str, sid: str, key: str | None = None) -> list[MediaJob]:
        """只接受本人的对话任务。提交与重放时由调用者先锁住主线。"""
        query = select(MediaJob).where(MediaJob.chat_thread_id == sid, MediaJob.owner == owner)
        if key:
            query = query.where(MediaJob.request_key == key)
        return list(
            await self.session.scalars(query.order_by(MediaJob.updated.desc(), MediaJob.id))
        )

    async def recent(self, owner: str) -> list[ChatThread]:
        return list(
            await self.session.scalars(
                select(ChatThread)
                .where(ChatThread.owner == owner, ChatThread.lifecycle == "active")
                .order_by(ChatThread.updated.desc(), ChatThread.id)
                .limit(30)
            )
        )

    async def active(self, sid: str) -> ChatDelivery | None:
        return await self.session.scalar(
            select(ChatDelivery).where(
                ChatDelivery.thread == sid,
                ChatDelivery.state.in_(("preparing", "pending", "approved")),
            )
        )

    async def by_key(self, sid: str, key: str) -> ChatDelivery | None:
        return await self.session.scalar(
            select(ChatDelivery).where(ChatDelivery.thread == sid, ChatDelivery.request_key == key)
        )

    async def delivery(self, sid: str, identifier: str) -> ChatDelivery:
        row = await self.session.scalar(
            select(ChatDelivery).where(ChatDelivery.thread == sid, ChatDelivery.id == identifier)
        )
        if not row:
            raise DomainError(404, "找不到本次保存操作")
        return row

    async def versions(self, sid: str) -> list[ChatDelivery]:
        return list(
            await self.session.scalars(
                select(ChatDelivery)
                .where(ChatDelivery.thread == sid, ChatDelivery.state == "committed")
                .order_by(ChatDelivery.version.desc())
                .limit(100)
            )
        )
