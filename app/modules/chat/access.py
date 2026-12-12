"""Guard legacy business endpoints once PG owns chat membership."""

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.contracts import CurrentUser
from app.db.session import get_session
from app.err import BizError, CommonErr
from app.modules.chat.message_service import identity, require_member
from app.ports.authz import get_current_user


async def require_chat_access(
    request: Request, cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    if settings.chat_transport != "centrifugo":
        return
    uid = await identity(cur.id)
    room_id = request.path_params.get("room_id")
    if not room_id:
        return
    # Accept/decline happen before membership exists and authorize by invitee id.
    if request.url.path.endswith(("/invites/accept", "/invites/decline")):
        return
    _, member = await require_member(db, room_id, uid, lock=request.method != "GET")
    if request.method == "GET":
        return
    path = request.url.path
    manager_action = (
        "/timeout" in path or "/mls/enable" in path or "/pins" in path
        or "/kick/" in path or "/mute/" in path or "/unmute/" in path
    )
    target = request.path_params.get("account_id")
    if "/state" in path or path.endswith("/nick"):
        manager_action = target != uid
    if manager_action and member.role not in {"owner", "admin"}:
        raise BizError(CommonErr.FORBIDDEN)
