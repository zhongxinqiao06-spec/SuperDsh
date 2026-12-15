"""对话制作是已有媒体任务的第三种归属。任务只重放冻结工程，不发起模型或供应商调用。"""

import asyncio
import logging
from typing import TYPE_CHECKING, cast
from uuid import uuid4

from app.infrastructure.errors import DomainError
from app.modules.identity.entity.bo.models import Account
from app.modules.identity.service.identity import IdentityService
from app.modules.studio.dao.chat_dao import ChatDao
from app.modules.studio.dao.production_dao import ProductionDao
from app.modules.studio.entity.do.models import MediaJob
from app.modules.studio.entity.vo.chat_vo import CreateChatRender
from app.modules.studio.entity.vo.studio_vo import identifier
from toolkits.studio_chat.background_render import build_recipe, cache_space, run_batch
from toolkits.studio_chat.workspace import Workspace, encode, sha

if TYPE_CHECKING:
    from app.modules.studio.service.chat_creation_service import ChatCreationService

logger = logging.getLogger(__name__)
# 变更投影、插值或帧合成语义时必须换版，旧任务不得混合渲染。
RENDERER = "cpu-scene-1"


def _render_recipe(space: Workspace, source: dict, seconds: int, fps: int) -> dict:
    """共享交互制品类型的程序没有可重放的机位，受理前先核验工作稿。"""
    if source["kind"] == "interaction" and "program" in space.get(source["ref"], "interaction"):
        raise DomainError(422, "该程序由实时操作驱动，无法用场景机位制作后台短片")
    return build_recipe(space, source, seconds, fps)


def render_view(job: MediaJob) -> dict:
    """任务摘要不传工程、缓存键、模型配置和运行令牌。"""
    p = job.payload
    return {
        "id": job.id,
        "threadId": job.chat_thread_id,
        "state": job.state,
        "revision": job.revision,
        "error": job.error,
        "updated": job.updated.isoformat(),
        "sourceRef": p["recipe"]["source"],
        "ref": p.get("candidate", {}).get("ref"),
        "summary": p["summary"],
        "frames": p["frames"],
        "completed": p["completed"],
        "baseRevision": p["baseRevision"],
    }


class ChatRenderService:
    """主线锁保护受理，短事务和执行令牌保护进度。每批释放工作进程给其他工具。"""

    def __init__(self, chat: "ChatCreationService") -> None:
        self.chat = chat
        self.db = chat.works.database

    async def rows(self, account: Account, sid: str, binding: str) -> list[MediaJob]:
        async with self.db.sessions() as session:
            jobs = await ChatDao(session).renders(account.user_id, sid)
            return [job for job in jobs if job.payload["bindingId"] == binding]

    async def create(self, account: Account, sid: str, body: CreateChatRender) -> dict:
        """同键返回第一次受理结果。不同标签页也不能同时启动同一主线的两个长任务。"""
        if not body.confirmed:
            raise DomainError(422, "请确认时长和制作范围")
        binding = await self.chat.tools.bindings.frozen(account, sid)
        space = await self.chat.tools.workspace(account, sid, binding.id)
        request_hash = sha(encode(body.model_dump()))

        def replay(job: MediaJob) -> dict:
            if job.payload["requestHash"] != request_hash or job.payload["bindingId"] != binding.id:
                raise DomainError(409, "此请求号已用于另一份制作方案")
            return render_view(job)

        async with self.db.sessions() as session:
            previous = await ChatDao(session).renders(account.user_id, sid, body.requestKey)
            if previous:
                return replay(previous[0])
        detail = await self.chat.detail(account, sid)
        source = next((c for c in detail["candidates"] if c["ref"] == body.ref), None)
        if (
            not source
            or source["kind"] not in {"scene", "interaction", "video"}
            or source["checked"] is not True
        ):
            raise DomainError(409, "请先选择已通过复核的场景、漫游或短片")
        if detail["revision"] != body.revision or detail["lifecycle"] != "active":
            raise DomainError(409, "作品版本已变化或已归档，请刷新")
        try:
            recipe = await asyncio.to_thread(_render_recipe, space, source, body.seconds, body.fps)
        except ValueError as exc:
            raise DomainError(422, str(exc)) from None
        purpose = await self.chat.authorize(account, sid, binding.id)
        recipe.update(renderer=RENDERER, bindingId=binding.id, purpose=purpose)
        async with self.db.sessions.begin() as session:
            dao = ChatDao(session)
            thread = await dao.thread(account.user_id, sid, lock=True)
            jobs = await dao.renders(account.user_id, sid)
            for job in jobs:
                if job.request_key == body.requestKey:
                    return replay(job)
            if (
                thread.revision != body.revision
                or thread.lifecycle != "active"
                or await dao.active(sid)
            ):
                raise DomainError(409, "作品已更新、归档或正在保存，请刷新后重试")
            if any(job.state in {"queued", "rendering"} for job in jobs):
                raise DomainError(409, "此对话已有后台制作任务，可在制作任务中查看进度")
            label = "巡游短片与漫游" if source["kind"] == "interaction" else "短片"
            job = MediaJob(
                id=identifier(),
                owner=account.user_id,
                chat_thread_id=sid,
                revision=1,
                subject="render",
                kind="chat_render",
                state="queued",
                request_key=body.requestKey,
                payload={
                    "owner": account.user_id,
                    "recipe": recipe,
                    "digest": sha(encode(recipe)),
                    "bindingId": binding.id,
                    "baseRevision": body.revision,
                    "requestHash": request_hash,
                    "keys": [],
                    "completed": 0,
                    "frames": body.seconds * body.fps,
                    "summary": f"{label} · {body.seconds} 秒 · {body.fps} 帧/秒",
                },
            )
            session.add(job)
            await session.flush()
            return render_view(job)

    async def _owns(self, identity: str, token: str) -> bool:
        async with self.db.sessions() as session:
            job = await ProductionDao(session).job(identity)
            return (
                job.state == "rendering"
                and job.payload.get("token") == token
                and not job.cancel_requested
            )

    async def _batch(self, identity: str, token: str, args: dict) -> dict | None:
        task = self.chat.tools.workers.submit(run_batch, args, timeout=240)
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=1)
                if not await self._owns(identity, token):
                    return None
            return task.result()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _save(
        self,
        identity: str,
        token: str,
        keys: list[str],
        candidate: dict | None = None,
        error: str | None = None,
    ) -> bool:
        async with self.db.sessions.begin() as session:
            job = await ProductionDao(session).job(identity, lock=True)
            if (
                job.state != "rendering"
                or job.payload.get("token") != token
                or job.cancel_requested
            ):
                return False
            job.payload = {
                **job.payload,
                "keys": keys,
                "completed": len(keys),
                "checkpoint": sha(encode([identity, job.payload["digest"], keys])),
            }
            if error:
                job.state, job.error = "failed", error
            elif candidate:
                job.state = "ready"
                job.payload = {**job.payload, "candidate": candidate, "keys": []}
            if candidate or error:
                job.revision += 1
                job.payload = {**job.payload, "token": None}
            return True

    async def process(self, job: MediaJob, identity: IdentityService) -> None:
        """租约切换后只有新令牌能落库。关页不影响任务，进程停止保留最后一批已提交帧。"""
        token = uuid4().hex
        async with self.db.sessions.begin() as session:
            current = await ProductionDao(session).job(job.id, lock=True)
            if (
                current.state != "queued"
                or current.kind != "chat_render"
                or current.cancel_requested
            ):
                return
            current.state = "rendering"
            p = current.payload = {**current.payload, "token": token}
        keys = list(p["keys"])
        space: Workspace | None = None
        sid = str(job.chat_thread_id)
        clean = False
        restoring = bool(keys)
        try:
            if keys and p.get("checkpoint") != sha(encode([job.id, p["digest"], keys])):
                keys = []
                raise DomainError(409, "断点校验失败，继续时将从首帧开始")
            owner = await identity.get_account(str(job.owner))
            purpose = await self.chat.authorize(owner, sid, p["bindingId"])
            if (
                p["recipe"]["renderer"] != RENDERER
                or p["recipe"]["purpose"] != purpose
                or sha(encode(p["recipe"])) != p["digest"]
            ):
                raise DomainError(409, "制作环境或方案已变化，请从原候选重新制作")
            while True:
                account = await identity.get_account(str(job.owner))
                space = await self.chat.tools.workspace(account, sid, p["bindingId"])
                async with self.db.sessions() as session:
                    thread = await ChatDao(session).thread(account.user_id, sid)
                    if thread.lifecycle != "active":
                        raise DomainError(409, "作品已归档，恢复后可继续制作")
                if restoring:
                    # 首批前校验断点，缺失或损坏只回退到最后一帧连续可用的位置。
                    cache = cache_space(space, job.id, p["digest"])
                    length = await asyncio.to_thread(cache.valid_prefix, keys)
                    if length < len(keys):
                        keys = keys[:length]
                        if not await self._save(job.id, token, keys):
                            break
                    restoring = False
                result = await self._batch(
                    job.id,
                    token,
                    {
                        "root": str(space.root),
                        "scope": space.directory.name,
                        "recipe": p["recipe"],
                        "digest": p["digest"],
                        "job": job.id,
                        "keys": keys,
                    },
                )
                if result is None:
                    break
                candidate = cast(dict | None, result.get("candidate"))
                if candidate:
                    await self.chat.authorize(
                        await identity.get_account(account.user_id), sid, p["bindingId"]
                    )
                    clean = await self._save(job.id, token, keys, candidate)
                    break
                keys = [*keys, *result["batch"]]
                if not await self._save(job.id, token, keys):
                    break
        except Exception as exc:
            if not isinstance(exc, DomainError):
                logger.exception("后台制作失败")
            error = (
                exc.detail
                if isinstance(exc, DomainError) and exc.status < 500
                else "本地渲染中断，可从已完成帧继续"
            )
            await self._save(job.id, token, keys, error=error)
        if space is not None:
            if not clean:
                async with self.db.sessions() as session:
                    clean = (await ProductionDao(session).job(job.id)).state == "cancelled"
            if clean:
                try:
                    await asyncio.to_thread(cache_space(space, job.id, p["digest"]).discard_frames)
                except (OSError, DomainError):
                    logger.warning("本地制作临时帧未清理，已保留任务记录")
