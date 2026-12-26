"""Guard legacy business endpoints once PG owns chat membership."""

from __future__ import annotations

import uuid

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import CurrentUser
from app.db.session import get_session
from app.err import BizError, CommonErr
from app.modules.chat import roles
from app.modules.chat.message_service import identity, require_member
from app.modules.chat.models import ChatMember
from app.ports.authz import get_current_user

#: 通话治理路径的 ``account_id`` 是 auth user uuid，其余路径是 chat uid。
_CALL_PATHS = ("/kick/", "/mute/", "/unmute/")


async def _target_role(
    db: AsyncSession, room_id: str, target: str, *, as_user_id: bool
) -> str | None:
    """目标成员的角色；不是房间成员时返回 ``None``，交给下游按既有语义处理。"""
    stmt = select(ChatMember).where(ChatMember.room_id == room_id)
    if as_user_id:
        try:
            user_id = uuid.UUID(target)
        except ValueError:
            return None
        stmt = stmt.where(ChatMember.user_id == user_id)
    else:
        stmt = stmt.where(ChatMember.account_id == target)
    row = await db.scalar(stmt)
    if row is None or row.left_at:
        return None
    return row.role


async def require_chat_access(
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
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
        "/timeout" in path
        or "/mls/enable" in path
        or "/pins" in path
        or "/kick/" in path
        or "/mute/" in path
        or "/unmute/" in path
    )
    target = request.path_params.get("account_id")
    if "/state" in path or path.endswith("/nick"):
        manager_action = target != uid
    if not manager_action:
        return
    if not roles.is_manager(member.role):
        raise BizError(CommonErr.FORBIDDEN)
    # 管理资格之外还要看目标层级：管理员之间互不可管，群主不可被任何人管理。
    if not target or target == uid:
        return
    target_role = await _target_role(
        db, room_id, target, as_user_id=any(mark in path for mark in _CALL_PATHS)
    )
    if target_role is not None:
        roles.require_can_manage(member.role, target_role, action="manage")
