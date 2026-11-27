"""聊天业务面：用户搜索、邀请审批、消息举报。

Tinode 负责消息与房间；这里只补 LKM 才能做的身份/审批/治理。跨 realm 的身份读一律
经 ``core.ports.chat_identity``（auth 库会话由路由传入）。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatInvite
from app.modules.chat.schemas import ChatReportRequest, InviteCreateRequest
from core.db.base import now_iso
from core.err import BizError, CommonErr
from core.ports import chat_identity as chat_identity_port
from core.ports import notification as notification_port
from core.ports import reports as reports_port


def account_json(row: dict[str, Any], base_url: str) -> dict[str, Any]:
    """auth 身份行 → 桌面 ``SnAccount.fromJson`` 能吃的形状。"""
    user_id = row["user_id"]
    name = row["username"]
    nick = row["nickname"] or name
    created = row["created_at"].isoformat()
    updated = row["updated_at"].isoformat()
    picture = None
    if row["avatar"]:
        avatar = row["avatar"]
        picture = {
            "id": avatar,
            "name": "avatar",
            "mime_type": "image/*",
            "url": f"{base_url}api/v1/auth/avatar/{user_id}?v={avatar}",
        }
    return {
        "id": str(user_id),
        "name": name,
        "nick": nick,
        "language": "",
        "region": "",
        "is_superuser": row["account_level"] == "admin",
        "automated_id": None,
        "profile": {
            "id": str(user_id),
            "experience": 0,
            "level": 1,
            "leveling_progress": 0.0,
            "picture": picture,
            "background": None,
            "verification": None,
            "created_at": created,
            "updated_at": updated,
            "deleted_at": None,
        },
        "perk_subscription": None,
        "badges": [],
        "contacts": [],
        "activated_at": None,
        "created_at": created,
        "updated_at": updated,
        "deleted_at": None,
        # 供桌面判断该用户是否已开通聊天；SnAccount.fromJson 忽略未知键。
        "tinode_uid": (
            f"usr{row['tinode_uid']}" if row["tinode_uid"] else None
        ),
    }


async def search_users(
    auth_db: AsyncSession, query: str | None, *, base_url: str, limit: int = 20
) -> list[dict[str, Any]]:
    rows = await chat_identity_port.search_users(auth_db, query, limit=limit)
    return [account_json(row, base_url) for row in rows]


async def resolve_uids(
    auth_db: AsyncSession, account_ids: list[uuid.UUID]
) -> list[dict[str, Any]]:
    mapping = await chat_identity_port.resolve_uids(auth_db, account_ids)
    return [
        {
            "account_id": str(account_id),
            "tinode_uid": (
                f"usr{mapping[account_id]}"
                if mapping.get(account_id)
                else None
            ),
        }
        for account_id in account_ids
    ]


async def resolve_profiles(
    auth_db: AsyncSession, tinode_uids: list[str], *, base_url: str
) -> list[dict[str, Any]]:
    rows = await chat_identity_port.profiles_by_tinode_uids(
        auth_db, tinode_uids
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        user_id = row["user_id"]
        out.append(
            {
                "tinode_uid": f"usr{row['tinode_uid']}",
                "account_id": str(user_id),
                "username": row["username"],
                "name": row["nickname"] or row["username"],
                "nickname": row["nickname"],
                "avatar_url": (
                    f"{base_url}api/v1/auth/avatar/{user_id}"
                    f"?v={row['avatar']}"
                    if row["avatar"]
                    else None
                ),
            }
        )
    return out


def _invite_json(
    invite: ChatInvite, inviter: dict[str, Any] | None
) -> dict[str, Any]:
    return {
        "id": str(invite.id),
        "room_id": invite.room_id,
        "room_name": invite.room_name,
        "inviter_id": str(invite.inviter_id),
        "inviter_name": (
            (inviter["nickname"] or inviter["username"]) if inviter else None
        ),
        "inviter_username": inviter["username"] if inviter else None,
        "invitee_id": str(invite.invitee_id),
        "role": invite.role,
        "status": invite.status,
        "created_at": invite.created_at.isoformat(),
    }


async def create_invite(
    db: AsyncSession,
    auth_db: AsyncSession,
    inviter_id: uuid.UUID,
    payload: InviteCreateRequest,
) -> dict[str, Any]:
    if payload.user_id == inviter_id:
        raise BizError(CommonErr.INVALID_INPUT, "不能邀请自己")
    invitee = await chat_identity_port.profiles_by_user_ids(
        auth_db, [payload.user_id]
    )
    if not invitee:
        raise BizError(CommonErr.NOT_FOUND, "用户不存在")

    existing = await db.scalar(
        select(ChatInvite).where(
            ChatInvite.room_id == payload.room_id,
            ChatInvite.invitee_id == payload.user_id,
            ChatInvite.status == "pending",
        )
    )
    if existing is not None:
        return _invite_json(existing, None)

    invite = ChatInvite(
        room_id=payload.room_id,
        room_name=payload.room_name,
        inviter_id=inviter_id,
        invitee_id=payload.user_id,
        role=payload.role,
    )
    db.add(invite)
    await db.flush()
    await notification_port.create(
        db,
        user_id=payload.user_id,
        type="chat_invited",
        actor_id=inviter_id,
        payload={
            "invite_id": str(invite.id),
            "room_id": payload.room_id,
            "room_name": payload.room_name,
        },
    )
    return _invite_json(invite, None)


async def list_invites(
    db: AsyncSession, auth_db: AsyncSession, invitee_id: uuid.UUID
) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(ChatInvite)
            .where(
                ChatInvite.invitee_id == invitee_id,
                ChatInvite.status == "pending",
            )
            .order_by(ChatInvite.created_at.desc())
        )
    ).all()
    if not rows:
        return []
    inviters = {
        row["user_id"]: row
        for row in await chat_identity_port.profiles_by_user_ids(
            auth_db, [invite.inviter_id for invite in rows]
        )
    }
    return [_invite_json(invite, inviters.get(invite.inviter_id)) for invite in rows]


async def respond_invite(
    db: AsyncSession,
    invitee_id: uuid.UUID,
    room_id: str,
    *,
    accept: bool,
) -> dict[str, Any]:
    invite = await db.scalar(
        select(ChatInvite).where(
            ChatInvite.room_id == room_id,
            ChatInvite.invitee_id == invitee_id,
            ChatInvite.status == "pending",
        )
    )
    if invite is None:
        raise BizError(CommonErr.NOT_FOUND, "没有待处理的邀请")
    invite.status = "accepted" if accept else "declined"
    invite.responded_at = now_iso()
    await db.flush()
    await notification_port.create(
        db,
        user_id=invite.inviter_id,
        type=(
            "chat_invite_accepted" if accept else "chat_invite_declined"
        ),
        actor_id=invitee_id,
        payload={
            "invite_id": str(invite.id),
            "room_id": invite.room_id,
            "room_name": invite.room_name,
        },
    )
    return _invite_json(invite, None)


async def report_message(
    db: AsyncSession,
    reporter_id: uuid.UUID,
    reporter_name: str,
    payload: ChatReportRequest,
) -> dict[str, bool]:
    reason = payload.reason.strip()
    if payload.detail:
        reason = f"{reason} | {payload.detail.strip()}"[:500]
    await reports_port.create_if_absent(
        db,
        type="chat",
        target_id=payload.message_id,
        target_title=f"聊天消息 · {payload.room_id}",
        reporter_id=reporter_id,
        reporter_name=reporter_name,
        reason=reason,
    )
    return {"ok": True}


def ban_json(row: dict[str, Any]) -> dict[str, Any]:
    until = row["banned_until"]
    return {
        "user_id": str(row["user_id"]),
        "username": row["username"],
        "nickname": row["nickname"],
        "banned_until": until.isoformat() if until else None,
        "reason": row["reason"],
        "created_by": str(row["created_by"]) if row["created_by"] else None,
        "created_at": (
            row["created_at"].isoformat()
            if isinstance(row["created_at"], datetime.datetime)
            else row["created_at"]
        ),
        "active": row["active"],
    }
