"""办公首页只读成果入口，未授权的账号不能枚举会话与文件。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.api.dependencies import current_account
from app.infrastructure.errors import DomainError
from app.modules.conversations.entity.vo.conversation_dto import MessageInput
from app.modules.identity.entity.bo.models import Account

router = APIRouter(prefix="/office", tags=["office"])


@router.get("/chat/capabilities")
async def chat_capabilities(
    request: Request, account: Annotated[Account, Depends(current_account)]
) -> dict:
    """只查询办公创作资格和真实渲染依赖。"""
    account.require("products.office")
    service = request.app.state.services.office_chat
    if not service:
        return {"enabled": False}
    return await service.capabilities(account)


@router.post("/chat/threads")
async def start_chat(
    request: Request, body: MessageInput, account: Annotated[Account, Depends(current_account)]
) -> dict:
    """首次明确发送时装配专用助手，后续继续使用工作台会话接口。"""
    account.require("products.office")
    service = request.app.state.services.office_chat
    if not service:
        raise DomainError(409, "办公创作暂未启用")
    return await service.start(account, body)


@router.get("/recent-deliverables")
async def recent_deliverables(
    request: Request,
    account: Annotated[Account, Depends(current_account)],
    limit: Annotated[int, Query(ge=1, le=10)] = 4,
) -> dict[str, object]:
    """按真实入库时间返回有限成果，客户端持稳定会话与成果 ID 打开。"""
    return await request.app.state.services.evidence.recent_office_deliverables(account, limit)
