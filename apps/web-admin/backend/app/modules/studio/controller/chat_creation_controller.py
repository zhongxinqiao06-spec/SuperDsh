"""娱乐端专属创作线程。消息、快照和中断沿用原生会话路由。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request, Response

from app.api.dependencies import require_permission
from app.infrastructure.errors import DomainError
from app.modules.identity.entity.bo.models import Account
from app.modules.studio.entity.vo.chat_vo import (
    ArchiveChatWork,
    ConfirmChatWork,
    CreateChatRender,
    CreateChatThread,
    PrepareChatWork,
)
from app.modules.studio.service.chat_creation_service import ChatCreationService
from app.modules.studio.service.chat_delivery_service import ChatDeliveryService
from app.modules.studio.service.chat_work_service import ChatWorkService

router = APIRouter(prefix="/studio/chat", tags=["对话创作"])
User = Annotated[Account, Depends(require_permission("products.entertainment"))]
Thread = Annotated[str, Path(pattern=r"^sess_[a-f0-9]{32}$")]
Identifier = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]


def _works(request: Request) -> ChatWorkService:
    return request.app.state.services.chat_works


def _delivery(request: Request) -> ChatDeliveryService:
    _service(request)
    return request.app.state.services.chat_delivery


@router.get("/threads")
async def recent(request: Request, account: User) -> dict:
    """返回本人最近的未归档主线。"""
    return await _works(request).recent(account)


@router.get("/threads/{thread}")
async def detail(thread: Thread, request: Request, account: User) -> dict:
    """恢复真实候选、当前版本和未决保存。"""
    return await _service(request).detail(account, thread)


@router.post("/threads/{thread}/renders")
async def render(thread: Thread, body: CreateChatRender, request: Request, account: User) -> dict:
    """显式确认后委托已有媒体调度器从同一工程后台制作。"""
    return await _service(request).renders.create(account, thread, body)


@router.get("/threads/{thread}/renders")
async def renders(thread: Thread, request: Request, account: User) -> dict:
    """只读进度，关页或重新登录后仍可查询。"""
    return await _works(request).render_status(account, thread)


@router.post("/threads/{thread}/deliveries")
async def plan(thread: Thread, body: PrepareChatWork, request: Request, account: User) -> dict:
    """复核选定的图片，生成待本人确认的保存方案。"""
    return await _delivery(request).prepare(account, thread, body)


@router.post("/threads/{thread}/deliveries/{key}/confirm")
async def confirm(
    thread: Thread, key: Identifier, body: ConfirmChatWork, request: Request, account: User
) -> dict:
    """在原审批和文件收据上提交或续办。"""
    return await _delivery(request).resolve(account, thread, key, body.planHash)


@router.post("/threads/{thread}/deliveries/{key}/cancel")
async def cancel(thread: Thread, key: Identifier, request: Request, account: User) -> dict:
    """用户拒绝本次保存，候选仍可继续编辑。"""
    return await _delivery(request).resolve(account, thread, key, None)


@router.get("/works/{work}")
async def work_detail(work: Identifier, request: Request, account: User) -> dict:
    """返回作品历史，不要求模型在线。"""
    return await _works(request).detail(account, work, work=True)


@router.post("/works/{work}/archive")
async def archive(work: Identifier, body: ArchiveChatWork, request: Request, account: User) -> dict:
    """按当前目录修订归档或恢复。"""
    return await _works(request).archive(account, work, body)


@router.get("/works/{work}/versions/{version}/{role}")
async def download(
    work: Identifier, version: Identifier, role: str, request: Request, account: User
) -> Response:
    """仅输出经校验的已交付图片或源稿。"""
    data, mime = await _works(request).file(account, work, version, role)
    return Response(
        data,
        media_type=mime,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


def _service(request: Request) -> ChatCreationService:
    service: ChatCreationService | None = request.app.state.services.studio_chat
    if not service:
        raise DomainError(404, "对话创作尚未开通")
    return service


@router.get("/capabilities")
async def capabilities(request: Request, account: User) -> dict[str, object]:
    """读取本账号当前资格，禁止因探测启动模型。"""
    if request.app.state.services.studio_chat is None:
        return {"enabled": False}
    return await _service(request).capabilities(account)


@router.post("/tools/refresh")
async def refresh_tools(request: Request, account: User) -> dict[str, int]:
    """确认更新本人对话创作工具。工具与版本只来自服务端预置包。"""
    return await _service(request).refresh_tools(account)


@router.post("/threads")
async def create(body: CreateChatThread, request: Request, account: User) -> dict[str, object]:
    """只创建专属线程，发送消息由调用方另行提供稳定操作号。"""
    return await _service(request).create(account, body.requestKey)


@router.post("/threads/{thread}/runtime/prepare")
async def prepare(thread: Thread, request: Request, account: User) -> dict[str, object]:
    """显式准备当前账号的原生 DSH。"""
    return await _service(request).runtime_state(account, thread, True)


@router.get("/threads/{thread}/runtime")
async def status(thread: Thread, request: Request, account: User) -> dict[str, object]:
    """查询就绪状态，不创建第二个执行者。"""
    return await _service(request).runtime_state(account, thread, False)


@router.get("/threads/{thread}/candidates/{candidate}/media/{role}")
async def media(
    thread: Thread,
    candidate: Annotated[str, Path(pattern=r"^(image|video|interaction)_[a-f0-9]{64}$")],
    role: str,
    request: Request,
    account: User,
) -> Response:
    """所有媒体均需登录，页面按纯文本传送，禁止同源内联执行。"""
    data, mime = await _service(request).media(account, thread, candidate, role)
    return Response(
        data,
        media_type=mime,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/threads/{thread}/candidates/{candidate}/preview")
async def preview(
    thread: Thread,
    candidate: Annotated[str, Path(pattern=r"^image_[0-9a-f]{64}$")],
    request: Request,
    account: User,
) -> Response:
    """预览不登记文件，也不允许共享代理缓存。"""
    data = await _service(request).preview(account, thread, candidate)
    return Response(
        data,
        media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )
