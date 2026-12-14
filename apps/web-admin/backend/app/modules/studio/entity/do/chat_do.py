"""创作主线先是私有草稿，首交时取得作品身份。每次成功交付即一个不可变版本。"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database import Base


class ChatThread(Base):
    """工作区与原生会话同号，作品号只在文件核验完成后分配。"""

    __tablename__ = "studio_chat_threads"
    __table_args__ = (UniqueConstraint("id", "owner", name="uq_chat_thread_owner"),)
    id: Mapped[str] = mapped_column(primary_key=True)
    owner: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    work_id: Mapped[str | None] = mapped_column(unique=True)
    title: Mapped[str]
    revision: Mapped[int] = mapped_column(default=0)
    version: Mapped[int] = mapped_column(default=0)
    lifecycle: Mapped[str] = mapped_column(default="active")
    updated: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ChatDelivery(Base):
    """保存操作与授权摘要一一对应，版本号和文件仅在提交时写入。"""

    __tablename__ = "studio_chat_deliveries"
    __table_args__ = (
        UniqueConstraint("thread", "request_key"),
        UniqueConstraint("thread", "version"),
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    thread: Mapped[str] = mapped_column(ForeignKey("studio_chat_threads.id", ondelete="CASCADE"))
    request_key: Mapped[str]
    binding: Mapped[str]
    base_revision: Mapped[int]
    title: Mapped[str]
    candidate: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[str]
    approval: Mapped[dict] = mapped_column(JSONB, default=dict)
    version: Mapped[int | None]
    outputs: Mapped[dict] = mapped_column(JSONB, default=dict)
    updated: Mapped[datetime] = mapped_column(DateTime(timezone=True))
