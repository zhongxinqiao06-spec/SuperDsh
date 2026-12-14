"""双文件交付。只接受用户选择的候选和同一份确认摘要，模型没有确认入口。"""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4
from weakref import WeakValueDictionary

from app.infrastructure.errors import DomainError
from app.modules.identity.entity.bo.models import Account
from app.modules.resources.entity.bo.resources import Binding
from app.modules.skills.service.binding_service import object_value
from app.modules.skills.service.runs import stable_hash
from app.modules.studio.dao.chat_dao import ChatDao
from app.modules.studio.entity.do.chat_do import ChatDelivery
from app.modules.studio.entity.vo.chat_vo import PrepareChatWork
from app.modules.studio.service.chat_creation_service import ChatCreationService
from app.modules.studio.service.chat_media import output_format
from app.modules.studio.service.chat_tool_service import delivery_scope
from app.modules.studio.service.chat_work_service import delivery_view


def _tool(binding: Binding, name: str) -> dict:
    for item in binding.snapshots:
        if item.get("kind") == "tool" and item.get("logicalId") == "studio_chat_" + name:
            return item
    raise DomainError(409, "当前快照缺少交付工具")


class ChatDeliveryService:
    """使用已有技能、审批和工具收据。锁仅串行同一线程请求，不在数据库事务内渲染。"""

    def __init__(self, chat: ChatCreationService) -> None:
        self.chat = chat
        self.execution = chat.execution
        self.db = chat.works.database
        self.locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    async def _binding(self, account: Account, sid: str) -> Binding:
        account.require("files.write")
        binding = await self.chat.tools.bindings.frozen(account, sid)
        await self.chat.authorize(account, sid, binding.id)
        return binding

    async def prepare(self, account: Account, sid: str, body: PrepareChatWork) -> dict:
        """创建或重放待确认交付单。相同请求号不允许替换标题、版本或图片。"""
        async with self.locks.setdefault(sid, asyncio.Lock()):
            binding = await self._binding(account, sid)
            conversation = await self.chat.conversations.own(account, sid, "sessions.run")
            detail = await self.chat.detail(account, sid)
            candidate = next((c for c in detail["candidates"] if c["ref"] == body.ref), None)
            async with self.db.sessions.begin() as session:
                dao = ChatDao(session)
                thread = await dao.thread(account.user_id, sid, lock=True)
                order = await dao.by_key(sid, body.requestKey)
                if order:
                    if (
                        order.candidate["ref"],
                        order.title,
                        order.base_revision,
                        order.binding,
                    ) != (body.ref, body.title.strip(), body.revision, binding.id):
                        raise DomainError(409, "本次操作号已用于其他内容")
                    if order.state != "preparing":
                        return delivery_view(order, thread)
                else:
                    if conversation.status in {
                        "starting",
                        "running",
                        "waiting_input",
                        "waiting_approval",
                    }:
                        raise DomainError(409, "创作仍在进行，请完成或停止本轮后再保存")
                    if (
                        thread.revision != body.revision
                        or thread.lifecycle != "active"
                        or await dao.active(sid)
                    ):
                        raise DomainError(409, "作品已更新、归档或正在保存，请刷新后重试")
                    if not candidate:
                        raise DomainError(404, "请选择本次会话的真实候选图")
                    if candidate.get("baseRevision", thread.revision) != thread.revision:
                        raise DomainError(409, "此结果基于旧版本，请在当前版本重新制作")
                    if candidate.get("checked") is False:
                        raise DomainError(409, "候选复核未通过，请先修改")
                    order = ChatDelivery(
                        id=uuid4().hex,
                        thread=sid,
                        request_key=body.requestKey,
                        binding=binding.id,
                        base_revision=body.revision,
                        title=body.title.strip(),
                        candidate=candidate,
                        state="preparing",
                        updated=datetime.now(UTC),
                    )
                    session.add(order)
            return await self._inspect(account, binding, order)

    async def _inspect(self, account: Account, binding: Binding, order: ChatDelivery) -> dict:
        sid, key = order.thread, order.id
        controls = self.execution.controls
        skill = next(
            (
                item
                for item in binding.snapshots
                if item.get("kind") == "skill"
                and item.get("logicalId") == "verify-revise"
                and item.get("program")
            ),
            None,
        )
        if not skill:
            raise DomainError(409, "缺少复核交付技能")
        run = await controls.invoke(
            account, binding, key, {"action": "start", "skillId": skill["id"]}
        )
        args = {k: order.candidate[k] for k in ("ref", "sha256")}
        token = delivery_scope.set((sid, binding.id, args["ref"]))
        try:
            checked = await self.execution.invoke(
                account, binding, _tool(binding, "review"), key + "-check", {"ref": args["ref"]}, {}
            )
            review = object_value(checked.get("structuredContent"))
            if (
                not review.get("passed")
                or not review.get("sourceReopened")
                or review.get("sha256") != args["sha256"]
            ):
                await self._cancel(account, binding, order)
                raise DomainError(409, "图片或源稿未通过复核，已保留候选，请修改后重试")
            prepared = await self.execution.invoke(
                account, binding, _tool(binding, "publish"), key, args, {}
            )
            plan = object_value(prepared.get("plan"))
            if (
                plan.get("mediaType") != output_format(order.candidate)[1]
                or plan.get("ref") != args["ref"]
                or plan.get("sha256") != args["sha256"]
            ):
                raise DomainError(409, "交付与候选不一致")
            approval = {
                "run": run["runId"],
                "confirmation": prepared["confirmation"],
                "sourceSha256": plan["sourceSha256"],
                "includesBase": plan["includesBase"],
                "digest": stable_hash([key, order.title, order.base_revision, plan]),
            }
        finally:
            delivery_scope.reset(token)
        async with self.db.sessions.begin() as session:
            dao = ChatDao(session)
            thread = await dao.thread(account.user_id, sid, lock=True)
            current = await dao.delivery(sid, key)
            if current.state == "preparing":
                current.state, current.approval = "pending", approval
            return delivery_view(current, thread)

    async def resolve(self, account: Account, sid: str, key: str, digest: str | None) -> dict:
        """确认须与预检完全一致。已提交返回原版本，部分登记通过同一工具回执续办。"""
        async with self.locks.setdefault(sid, asyncio.Lock()):
            binding = await self._binding(account, sid)
            async with self.db.sessions.begin() as session:
                dao = ChatDao(session)
                thread = await dao.thread(account.user_id, sid, lock=True)
                order = await dao.delivery(sid, key)
                if order.binding != binding.id or (
                    digest and order.approval.get("digest") != digest
                ):
                    raise DomainError(409, "确认内容已过期")
                if order.state in {"committed", "cancelled"}:
                    return delivery_view(order, thread)
                if thread.revision != order.base_revision or thread.lifecycle != "active":
                    raise DomainError(409, "作品已更新，请重新选择候选")
                if digest is None and order.state == "approved":
                    raise DomainError(409, "已接受保存，请核对原交付结果")
                if digest and order.state == "pending":
                    order.state = "approved"
            if digest is None:
                return await self._cancel(account, binding, order)
            if order.state != "approved":
                raise DomainError(409, "请先完成预检")
            return await self._commit(account, binding, order)

    async def _cancel(self, account: Account, binding: Binding, order: ChatDelivery) -> dict:
        """只取消本次未执行的审批，不丢弃候选或绕过平台未决工具保护。"""
        if order.approval:
            await self.execution.invoke(
                account,
                binding,
                _tool(binding, "publish"),
                order.id,
                {},
                {
                    "phase": "reject-confirmation",
                    "cancelledByUser": True,
                    "confirmation": order.approval["confirmation"],
                },
            )
        active = await self.execution.controls.active(account, binding)
        if active and active.request_id == order.id:
            await self.execution.skills.cancel(account, active.id, active.version)
        async with self.db.sessions.begin() as session:
            dao = ChatDao(session)
            thread = await dao.thread(account.user_id, order.thread, lock=True)
            current = await dao.delivery(order.thread, order.id)
            if current.state in {"preparing", "pending"}:
                current.state = "cancelled"
            return delivery_view(current, thread)

    async def _commit(self, account: Account, binding: Binding, order: ChatDelivery) -> dict:
        sid, ref = order.thread, order.candidate["ref"]
        token = delivery_scope.set((sid, binding.id, ref))
        try:
            result = await self.execution.invoke(
                account,
                binding,
                _tool(binding, "publish"),
                order.id,
                {},
                {"phase": "confirm-execute", "confirmation": order.approval["confirmation"]},
            )
        finally:
            delivery_scope.reset(token)
        outputs = {}
        main_role, main_type = output_format(order.candidate)
        artifacts = result.get("artifacts")
        if not isinstance(artifacts, list):
            raise DomainError(409, "缺少交付文件清单")
        for file in artifacts:
            if (
                not isinstance(file, dict)
                or file.get("candidateRef") != ref
                or file.get("sessionId") != sid
            ):
                raise DomainError(409, "文件不属于本次交付")
            role = file.get("role")
            expected = {
                main_role: (main_type, order.candidate["sha256"]),
                "source": ("application/json", order.approval["sourceSha256"]),
            }
            if (
                role not in expected
                or role in outputs
                or (file["mediaType"], file["sha256"]) != expected[role]
            ):
                raise DomainError(409, "交付文件摘要或类型不匹配")
            _, entry = await self.chat.works.files.read_bound(
                account, file["fileId"], "artifact", file["artifactId"]
            )
            # 文件服务将已验证的 JSON 源稿统一存为纯文本，工具清单保留语义类型。
            if entry["sha256"] != file["sha256"] or entry["mediaType"] != (
                "text/plain" if role == "source" else main_type
            ):
                raise DomainError(409, "私人文件内容已改变")
            outputs[role] = {k: file[k] for k in ("fileId", "artifactId", "sha256", "mediaType")}
        if set(outputs) != {main_role, "source"}:
            raise DomainError(409, "成品或源稿尚未登记完成，请重试保存")
        run = await self.execution.skills.read(account, order.approval["run"])
        if run.state != "completed":
            await self.execution.controls.invoke(
                account,
                binding,
                order.id + "-finish",
                {
                    "action": "submit",
                    "runId": run.id,
                    "outputJson": '{"summary":"已核验图片与可编辑源稿"}',
                },
            )
        await self.chat.authorize(account, sid, binding.id)
        async with self.db.sessions.begin() as session:
            dao = ChatDao(session)
            thread = await dao.thread(account.user_id, sid, lock=True)
            current = await dao.delivery(sid, order.id)
            if current.state == "committed":
                return delivery_view(current, thread)
            if (
                current.state != "approved"
                or thread.revision != order.base_revision
                or thread.lifecycle != "active"
            ):
                raise DomainError(409, "保存冲突，已保留原作品")
            for output in outputs.values():
                await self.chat.works.files.bind_studio_asset(
                    session, account, output["fileId"], order.id
                )
            thread.work_id = thread.work_id or uuid4().hex
            thread.title = order.title
            thread.version += 1
            thread.revision += 1
            thread.updated = current.updated = datetime.now(UTC)
            current.version, current.state, current.outputs = thread.version, "committed", outputs
            return delivery_view(current, thread)
