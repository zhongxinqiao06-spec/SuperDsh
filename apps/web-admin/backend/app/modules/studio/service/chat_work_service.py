"""聊天草稿与版本目录。只有双文件交付提交后主线才会出现在我的作品。"""

import asyncio
from datetime import UTC, datetime

from app.infrastructure.database import Database
from app.infrastructure.errors import DomainError
from app.modules.files.service.file_service import FileService
from app.modules.identity.entity.bo.models import Account
from app.modules.studio.dao.chat_dao import ChatDao
from app.modules.studio.entity.do.chat_do import ChatDelivery, ChatThread
from app.modules.studio.entity.vo.chat_vo import ArchiveChatWork
from app.modules.studio.service.chat_media import derived_media, output_format
from app.modules.studio.service.chat_render_service import render_view
from app.modules.studio.service.foundation_service import authorize


def summary(row: ChatThread) -> dict:
    """线程和作品共用的轻量摘要，不暴露绑定和内部凭据。"""
    return {
        "threadId": row.id,
        "workId": row.work_id,
        "revision": row.revision,
        "version": row.version,
        "title": row.title,
        "lifecycle": row.lifecycle,
        "updated": row.updated.isoformat(),
    }


def delivery_view(row: ChatDelivery, thread: ChatThread) -> dict:
    """浏览器只能看到展示和确认所需的信息，证明留在服务端。"""
    return {
        "id": row.id,
        "state": row.state,
        "threadId": thread.id,
        "workId": thread.work_id,
        "requestKey": row.request_key,
        "revision": row.base_revision,
        "version": row.version,
        "title": row.title,
        "candidate": row.candidate,
        "planHash": row.approval.get("digest"),
        "includesBase": row.approval.get("includesBase", False),
        "updated": row.updated.isoformat(),
    }


class ChatWorkService:
    """作品读取不要求模型在线，历史文件仍需核对本人权限、归属和摘要。"""

    def __init__(self, database: Database, files: FileService) -> None:
        self.database = database
        self.files = files

    async def register(self, account: Account, sid: str) -> None:
        """原生会话创建可重放，同一会话不会产生第二条主线。"""
        async with self.database.sessions.begin() as session:
            await ChatDao(session).register(account.user_id, sid, datetime.now(UTC))

    async def touch(self, account: Account, sid: str, text: str) -> None:
        """只在发言时刷新草稿时间，未保存的编辑不改变已入库作品的标题与排序。"""
        async with self.database.sessions.begin() as session:
            dao = ChatDao(session)
            thread = await dao.thread(account.user_id, sid, lock=True)
            if thread.lifecycle != "active" or await dao.active(sid):
                raise DomainError(409, "请先恢复作品或处理待确认的保存")
            if not thread.work_id:
                if thread.title == "新对话" and text.strip():
                    brief = text.partition("\n\n【画面操作】")[0]
                    thread.title = " ".join(brief.split())[:48] or thread.title
                thread.updated = datetime.now(UTC)

    async def recent(self, account: Account) -> dict:
        """最近对话供本人恢复，未保存的主线不会混入作品目录。"""
        authorize(account, "projects.read")
        account.require("sessions.read")
        async with self.database.sessions() as session:
            return {
                "items": [summary(row) for row in await ChatDao(session).recent(account.user_id)]
            }

    async def render_status(self, account: Account, sid: str) -> dict:
        """关闭创作能力后仍可查询本人已有任务，状态不依赖模型、运行端或冻结工具。"""
        authorize(account, "projects.read")
        account.require("sessions.read")
        account.require("files.read")
        async with self.database.sessions() as session:
            dao = ChatDao(session)
            await dao.thread(account.user_id, sid)
            return {"items": [render_view(job) for job in await dao.renders(account.user_id, sid)]}

    async def detail(self, account: Account, key: str, *, work: bool) -> dict:
        authorize(account, "projects.read")
        async with self.database.sessions() as session:
            dao = ChatDao(session)
            thread = await dao.thread(account.user_id, key, work=work)
            active = await dao.active(thread.id)
            return {
                **summary(thread),
                "pending": delivery_view(active, thread) if active and not work else None,
                "versions": [delivery_view(v, thread) for v in await dao.versions(thread.id)],
            }

    async def file(
        self, account: Account, work: str, identifier: str, role: str
    ) -> tuple[bytes, str]:
        """封面和版本文件只从已提交的专属版本引用读取。"""
        authorize(account, "projects.read")
        account.require("files.read")
        async with self.database.sessions() as session:
            dao = ChatDao(session)
            row = await dao.thread(account.user_id, work, work=True)
            version = await dao.delivery(row.id, identifier)
            main, mime = output_format(version.candidate)
            kind = version.candidate.get("kind", "image")
            roles = {main, "source", "viewer", "cover", "page"}
            if kind == "interaction" and version.candidate.get("hasVideo"):
                roles.add("video")
            if version.state != "committed" or role not in roles:
                raise DomainError(404, "该版本没有可读取的文件")
            key = "source" if role in ("source", "viewer") else main
            file = version.outputs[key]
        data, entry = await self.files.read_bound(
            account, file["fileId"], "studio-asset", identifier
        )
        expected = "text/plain" if key == "source" else mime
        if (
            entry["sha256"] != file["sha256"]
            or entry["mediaType"] != expected
            or file["mediaType"] != ("application/json" if key == "source" else mime)
        ):
            raise DomainError(409, "作品文件校验失败")
        if role in ("cover", "viewer", "page") or (role == "video" and kind == "interaction"):
            return await asyncio.to_thread(derived_media, kind, role, data)
        return data, file["mediaType"]

    async def archive(self, account: Account, work: str, body: ArchiveChatWork) -> dict:
        authorize(account, "projects.write")
        async with self.database.sessions.begin() as session:
            dao = ChatDao(session)
            thread = await dao.thread(account.user_id, work, work=True, lock=True)
            status = "archived" if body.archived else "active"
            if thread.lifecycle == status and thread.revision == body.revision + 1:
                return summary(thread)
            if thread.revision != body.revision or await dao.active(thread.id):
                raise DomainError(409, "作品已变化或存在待确认的保存，请刷新后操作")
            if thread.lifecycle != status:
                thread.lifecycle = status
                thread.revision += 1
                thread.updated = datetime.now(UTC)
            return summary(thread)
