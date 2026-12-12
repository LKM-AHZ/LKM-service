"""聊天业务面：用户搜索、邀请审批、消息举报。

Tinode 负责消息与房间；这里只补 LKM 才能做的身份/审批/治理。跨 realm 的身份读一律
经 ``core.ports.chat_identity``（auth 库会话由路由传入）。
"""

from __future__ import annotations

import contextlib
import datetime
import uuid
from typing import Any

import httpx
import jwt
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import (
    ChatCall,
    ChatGroup,
    ChatGroupRoom,
    ChatInvite,
    ChatMemberState,
    ChatMessageIndex,
    ChatMessagePin,
    ChatRoomMls,
)
from app.modules.chat.schemas import (
    ChatPinIn,
    ChatReportRequest,
    GroupIn,
    GroupPatch,
    IndexMessageIn,
    InviteCreateRequest,
    MemberStateIn,
)
from app.config import settings
from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.ports import chat_identity as chat_identity_port
from app.ports import notification as notification_port
from app.ports import reports as reports_port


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


def _profile_json(row: dict[str, Any], base_url: str) -> dict[str, Any]:
    user_id = row["user_id"]
    tinode_uid = row["tinode_uid"]
    return {
        "tinode_uid": f"usr{tinode_uid}" if tinode_uid else None,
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


async def resolve_profiles(
    auth_db: AsyncSession,
    *,
    tinode_uids: list[str],
    account_ids: list[uuid.UUID],
    base_url: str,
) -> list[dict[str, Any]]:
    """按 Tinode uid 和/或账号 id 解析展示资料；同一用户只返回一次。"""
    by_user: dict[uuid.UUID, dict[str, Any]] = {}
    if tinode_uids:
        for row in await chat_identity_port.profiles_by_tinode_uids(
            auth_db, tinode_uids
        ):
            by_user[row["user_id"]] = row
    if account_ids:
        for row in await chat_identity_port.profiles_by_user_ids(
            auth_db, account_ids
        ):
            by_user[row["user_id"]] = row
    return [_profile_json(row, base_url) for row in by_user.values()]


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
    from app.config import settings
    if settings.chat_transport == "centrifugo":
        from app.modules.chat.message_service import identity, require_member
        await require_member(db, payload.room_id, await identity(inviter_id), lock=True)
        if payload.role != 0:
            raise BizError(CommonErr.INVALID_INPUT, "Invites cannot grant administrative roles")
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
    from app.config import settings
    if accept and settings.chat_transport == "centrifugo":
        from app.modules.chat.room_service import join_room
        await join_room(db, room_id, invitee_id)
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


# ── 房间分组 ────────────────────────────────────────────────────────────
def group_json(
    row: ChatGroup, room_ids: list[str]
) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "account_id": str(row.account_id),
        "name": row.name,
        "color": row.color,
        "icon": row.icon,
        "order": row.order_index,
        "room_ids": room_ids,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


async def list_groups(
    db: AsyncSession, account_id: uuid.UUID
) -> list[dict[str, Any]]:
    groups = (
        await db.scalars(
            select(ChatGroup)
            .where(ChatGroup.account_id == account_id)
            .order_by(ChatGroup.order_index, ChatGroup.created_at)
        )
    ).all()
    if not groups:
        return []
    links = (
        await db.scalars(
            select(ChatGroupRoom)
            .where(ChatGroupRoom.group_id.in_([row.id for row in groups]))
            .order_by(ChatGroupRoom.position)
        )
    ).all()
    by_group: dict[uuid.UUID, list[str]] = {}
    for link in links:
        by_group.setdefault(link.group_id, []).append(link.room_id)
    return [group_json(row, by_group.get(row.id, [])) for row in groups]


async def create_group(
    db: AsyncSession, account_id: uuid.UUID, payload: GroupIn
) -> dict[str, Any]:
    row = ChatGroup(
        account_id=account_id,
        name=payload.name,
        color=payload.color,
        icon=payload.icon,
        order_index=payload.order,
    )
    db.add(row)
    await db.flush()
    return group_json(row, [])


async def _own_group(
    db: AsyncSession, account_id: uuid.UUID, group_id: uuid.UUID
) -> ChatGroup:
    row = await db.scalar(
        select(ChatGroup).where(
            ChatGroup.id == group_id,
            ChatGroup.account_id == account_id,
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "group not found")
    return row


async def patch_group(
    db: AsyncSession,
    account_id: uuid.UUID,
    group_id: uuid.UUID,
    payload: GroupPatch,
) -> dict[str, Any]:
    row = await _own_group(db, account_id, group_id)
    fields = payload.model_fields_set
    if "name" in fields and payload.name is not None:
        row.name = payload.name
    if "color" in fields:
        row.color = payload.color
    if "icon" in fields:
        row.icon = payload.icon
    if "order" in fields and payload.order is not None:
        row.order_index = payload.order
    await db.flush()
    room_ids = (
        await db.scalars(
            select(ChatGroupRoom.room_id)
            .where(ChatGroupRoom.group_id == row.id)
            .order_by(ChatGroupRoom.position)
        )
    ).all()
    return group_json(row, list(room_ids))


async def delete_group(
    db: AsyncSession, account_id: uuid.UUID, group_id: uuid.UUID
) -> None:
    row = await _own_group(db, account_id, group_id)
    await db.execute(
        delete(ChatGroupRoom).where(ChatGroupRoom.group_id == row.id)
    )
    await db.delete(row)
    await db.flush()


async def set_room_group(
    db: AsyncSession,
    account_id: uuid.UUID,
    room_id: str,
    group_id: uuid.UUID | None,
) -> None:
    if group_id is not None:
        await _own_group(db, account_id, group_id)
    own_ids = (
        await db.scalars(
            select(ChatGroup.id).where(ChatGroup.account_id == account_id)
        )
    ).all()
    if own_ids:
        await db.execute(
            delete(ChatGroupRoom).where(
                ChatGroupRoom.room_id == room_id,
                ChatGroupRoom.group_id.in_(own_ids),
            )
        )
    if group_id is not None:
        db.add(ChatGroupRoom(group_id=group_id, room_id=room_id))
    await db.flush()


# ── 成员状态 / 禁言 ─────────────────────────────────────────────────────
def _member_state_json(
    row: ChatMemberState | None, uid: str
) -> dict[str, Any]:
    return {
        "account_id": uid,
        "notify": row.notify_level if row and row.notify_level is not None else 3,
        "break_until": row.break_until if row else None,
        "timeout_until": row.timeout_until if row else None,
        "nick": row.nick if row else None,
    }


async def list_member_states(
    db: AsyncSession, room_id: str
) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(ChatMemberState).where(ChatMemberState.room_id == room_id)
        )
    ).all()
    return [_member_state_json(row, row.account_id) for row in rows]


async def _get_state(
    db: AsyncSession, room_id: str, uid: str
) -> ChatMemberState | None:
    return await db.get(ChatMemberState, (room_id, uid))


async def _get_or_create_state(
    db: AsyncSession, room_id: str, uid: str
) -> ChatMemberState:
    row = await _get_state(db, room_id, uid)
    if row is None:
        row = ChatMemberState(room_id=room_id, account_id=uid)
        db.add(row)
        await db.flush()
    return row


async def patch_member_state(
    db: AsyncSession, room_id: str, uid: str, payload: MemberStateIn
) -> dict[str, Any]:
    row = await _get_or_create_state(db, room_id, uid)
    fields = payload.model_fields_set
    if "notify_level" in fields:
        row.notify_level = payload.notify_level
    if "break_until" in fields:
        row.break_until = payload.break_until
    if "nick" in fields:
        row.nick = payload.nick
    await db.flush()
    return _member_state_json(row, uid)


async def clear_member_nick(
    db: AsyncSession, room_id: str, uid: str
) -> dict[str, Any]:
    row = await _get_or_create_state(db, room_id, uid)
    row.nick = None
    await db.flush()
    return _member_state_json(row, uid)


async def set_timeout(
    db: AsyncSession, room_id: str, uid: str, until: datetime.datetime
) -> dict[str, Any]:
    row = await _get_or_create_state(db, room_id, uid)
    row.timeout_until = until
    await db.flush()
    return _member_state_json(row, uid)


async def clear_timeout(
    db: AsyncSession, room_id: str, uid: str
) -> dict[str, Any]:
    row = await _get_or_create_state(db, room_id, uid)
    row.timeout_until = None
    await db.flush()
    return _member_state_json(row, uid)


# ── 房间 MLS 标记 ───────────────────────────────────────────────────────
def _mls_json(row: ChatRoomMls | None, room_id: str) -> dict[str, Any]:
    return {
        "room_id": room_id,
        "encryption_mode": row.encryption_mode if row else 0,
        "mls_group_id": row.mls_group_id if row else None,
    }


async def get_mls(db: AsyncSession, room_id: str) -> dict[str, Any]:
    return _mls_json(await db.get(ChatRoomMls, room_id), room_id)


async def list_mls_rooms(db: AsyncSession) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(ChatRoomMls).where(ChatRoomMls.encryption_mode > 0)
        )
    ).all()
    return [_mls_json(row, row.room_id) for row in rows]


async def enable_mls(db: AsyncSession, room_id: str) -> dict[str, Any]:
    row = await db.get(ChatRoomMls, room_id)
    if row is None:
        row = ChatRoomMls(room_id=room_id, encryption_mode=3)
        db.add(row)
    else:
        row.encryption_mode = 3
    await db.flush()
    return _mls_json(row, room_id)


# ── 通话（LiveKit）─────────────────────────────────────────────────────
def _livekit_config() -> tuple[str, str, str] | None:
    url = settings.livekit_url.strip().rstrip("/")
    key = settings.livekit_api_key.strip()
    secret = settings.livekit_api_secret.get_secret_value()
    if not (url and key and secret):
        return None
    return url, key, secret


def _livekit_token(
    identity: str,
    name: str,
    *,
    room_name: str,
    admin: bool,
    ttl_hours: int = 6,
) -> str:
    config = _livekit_config()
    assert config is not None
    _, key, secret = config
    video: dict[str, Any] = {
        "room": room_name,
        "roomJoin": True,
        "canPublish": True,
        "canSubscribe": True,
    }
    if admin:
        # roomAdmin 管参与者读写；DeleteRoom 另需 roomCreate（LiveKit 1.13 实测）。
        video = {"roomAdmin": True, "room": room_name, "roomCreate": True}
    now = datetime.datetime.now(datetime.UTC)
    return jwt.encode(
        {
            "iss": key,
            "sub": identity,
            "name": name,
            "nbf": int(now.timestamp()),
            "exp": int(
                (now + datetime.timedelta(hours=ttl_hours)).timestamp()
            ),
            "video": video,
        },
        secret,
        algorithm="HS256",
    )


def _call_json(row: ChatCall) -> dict[str, Any]:
    return {
        "id": row.call_id,
        "created_at": row.started_at,
        "updated_at": row.updated_at,
        "ended_at": row.ended_at,
        "sender_id": str(row.created_by),
        "sender": None,
        "room_id": row.room_id,
        "room": None,
        "upstream_config": None,
        "provider_name": "livekit",
        "session_id": row.call_id,
    }


async def _active_call(db: AsyncSession, room_id: str) -> ChatCall | None:
    return await db.scalar(
        select(ChatCall)
        .where(ChatCall.room_id == room_id, ChatCall.ended_at.is_(None))
        .order_by(ChatCall.started_at.desc())
        .limit(1)
    )


async def _livekit_twirp(
    method: str, body: dict[str, Any], *, room_name: str
) -> dict[str, Any]:
    config = _livekit_config()
    if config is None:
        return {}
    url, _, _ = config
    token = _livekit_token(
        "server", "server", room_name=room_name, admin=True
    )
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                f"{url}/twirp/livekit.RoomService/{method}",
                json=body,
                headers={"Authorization": f"Bearer {token}"},
            )
            response.raise_for_status()
            return response.json()
    except httpx.HTTPError:
        return {}


def _participants_json(payload: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for row in payload.get("participants", []) or []:
        if not isinstance(row, dict):
            continue
        out.append(
            {
                "identity": row.get("identity", ""),
                "name": row.get("name") or row.get("identity", ""),
                "joined_at": row.get("joinedAt") or row.get("joined_at"),
            }
        )
    return out


async def join_call(
    db: AsyncSession,
    room_id: str,
    *,
    user_id: uuid.UUID,
    identity: str,
    name: str,
    is_admin: bool,
) -> dict[str, Any]:
    config = _livekit_config()
    if config is None:
        raise BizError(CommonErr.UNAVAILABLE, "通话服务未配置")
    url, _, _ = config
    row = await _active_call(db, room_id)
    if row is None:
        row = ChatCall(
            room_id=room_id,
            call_id=uuid.uuid4().hex,
            created_by=user_id,
        )
        db.add(row)
        await db.flush()
    room_name = f"call:{row.call_id}"
    payload = await _livekit_twirp(
        "ListParticipants", {"room": room_name}, room_name=room_name
    )
    return {
        "provider": "livekit",
        "endpoint": settings.livekit_public_url.strip() or url,
        "token": _livekit_token(
            identity, name, room_name=room_name, admin=is_admin
        ),
        "call_id": row.call_id,
        "room_name": room_name,
        "is_admin": is_admin,
        "participants": _participants_json(payload),
    }


async def call_participants(
    db: AsyncSession, room_id: str
) -> list[dict[str, Any]]:
    row = await _active_call(db, room_id)
    if row is None or _livekit_config() is None:
        return []
    payload = await _livekit_twirp(
        "ListParticipants",
        {"room": f"call:{row.call_id}"},
        room_name=f"call:{row.call_id}",
    )
    return _participants_json(payload)


async def current_call(
    db: AsyncSession, room_id: str
) -> dict[str, Any]:
    row = await _active_call(db, room_id)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "no active call")
    return _call_json(row)


async def index_messages(
    db: AsyncSession, account_id: uuid.UUID, rows: list[IndexMessageIn]
) -> int:
    """把客户端同步到的明文消息写入搜索索引（幂等 upsert）。"""
    from sqlalchemy.dialects.postgresql import insert
    from app.config import settings
    for payload in rows:
        if settings.chat_transport == "centrifugo":
            from app.modules.chat.message_service import identity, require_member
            from app.modules.chat.models import ChatMessage
            uid = await identity(account_id)
            await require_member(db, payload.room_id, uid, lock=True)
            message = await db.get(ChatMessage, payload.message_id)
            if not message or message.room_id != payload.room_id or message.deleted_at or uid in (message.hidden_for or []):
                continue
        values = dict(account_id=account_id, room_id=payload.room_id,
            message_id=payload.message_id, sender_uid=payload.sender_uid,
            content=payload.content, sent_at=payload.sent_at,
            message_json=payload.message, room_json=payload.room, updated_at=now_iso())
        statement = insert(ChatMessageIndex).values(**values)
        updates = {k: v for k, v in values.items() if k != "room_json" or payload.room is not None}
        await db.execute(statement.on_conflict_do_update(
            constraint="uq_chat_message_index_slot", set_=updates))
    await db.flush()
    return len(rows)


# ── 置顶消息 ────────────────────────────────────────────────────────────
def _pin_json(row: ChatMessagePin) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "message_id": row.message_id,
        "chat_room_id": row.room_id,
        "pinned_by_member_id": str(row.pinned_by),
        "expires_at": row.expires_at,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "message": row.message_json,
    }


def _pin_expiry(
    raw: int | datetime.datetime | None,
) -> datetime.datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime.datetime):
        return raw
    # 桌面发 epoch 毫秒。
    return datetime.datetime.fromtimestamp(raw / 1000, tz=datetime.UTC)


async def list_pins(
    db: AsyncSession,
    room_id: str,
    *,
    include_expired: bool,
    take: int = 100,
    account_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    where = [ChatMessagePin.room_id == room_id]
    from app.config import settings
    if settings.chat_transport == "centrifugo":
        if account_id is None:
            raise BizError(CommonErr.FORBIDDEN)
        from app.modules.chat.message_service import identity
        from app.modules.chat.models import ChatMessage
        from sqlalchemy import cast
        from sqlalchemy.dialects.postgresql import JSONB
        uid = await identity(account_id)
        where.append(ChatMessagePin.message_id.in_(select(ChatMessage.id).where(
            ChatMessage.room_id == room_id, ChatMessage.deleted_at.is_(None),
            ~cast(ChatMessage.hidden_for, JSONB).contains([uid]))))
    if not include_expired:
        where.append(
            or_(
                ChatMessagePin.expires_at.is_(None),
                ChatMessagePin.expires_at > now_iso(),
            )
        )
    rows = (
        await db.scalars(
            select(ChatMessagePin)
            .where(*where)
            .order_by(ChatMessagePin.created_at.desc())
            .limit(take)
        )
    ).all()
    return [_pin_json(row) for row in rows]


async def upsert_pin(
    db: AsyncSession,
    account_id: uuid.UUID,
    room_id: str,
    payload: ChatPinIn,
) -> dict[str, Any]:
    """按 (room, message) 幂等置顶；重复 pin 只刷新到期时间与快照。"""
    row = await db.scalar(
        select(ChatMessagePin).where(
            ChatMessagePin.room_id == room_id,
            ChatMessagePin.message_id == payload.message_id,
        )
    )
    expires = _pin_expiry(payload.expires_at)
    if row is None:
        row = ChatMessagePin(
            room_id=room_id,
            message_id=payload.message_id,
            pinned_by=account_id,
            expires_at=expires,
            message_json=payload.message,
        )
        db.add(row)
    else:
        row.expires_at = expires
        if payload.message is not None:
            row.message_json = payload.message
        row.updated_at = now_iso()
    await db.flush()
    return _pin_json(row)


async def delete_pin(
    db: AsyncSession, room_id: str, pin_id: str
) -> dict[str, Any]:
    row = None
    with contextlib.suppress(ValueError):
        row = await db.scalar(
            select(ChatMessagePin).where(
                ChatMessagePin.room_id == room_id,
                ChatMessagePin.id == uuid.UUID(pin_id),
            )
        )
    if row is None:
        # 兼容旧客户端「pin.id == message_id」的删除形态。
        row = await db.scalar(
            select(ChatMessagePin).where(
                ChatMessagePin.room_id == room_id,
                ChatMessagePin.message_id == pin_id,
            )
        )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "pin not found")
    message_id = row.message_id
    await db.delete(row)
    await db.flush()
    # 桌面要把它回填进 Tinode 的 unpin 事件 meta。
    return {"message_id": message_id}


async def search_messages(
    db: AsyncSession,
    account_id: uuid.UUID,
    *,
    query: str,
    room_ids: list[str] | None,
    sender: str | None,
    after: datetime.datetime | None,
    before: datetime.datetime | None,
    offset: int,
    take: int,
) -> tuple[list[dict[str, Any]], int]:
    """按账号在已索引消息中检索，按房间分组返回原始消息 JSON。"""
    where = [
        ChatMessageIndex.account_id == account_id,
        ChatMessageIndex.content.ilike(f"%{query}%"),
    ]
    from app.config import settings
    if settings.chat_transport == "centrifugo":
        from app.modules.chat.models import ChatMember, ChatMessage, ChatRoom
        from app.modules.chat.message_service import identity
        from sqlalchemy import cast
        from sqlalchemy.dialects.postgresql import JSONB
        uid = await identity(account_id)
        where.append(ChatMessageIndex.message_id.in_(select(ChatMessage.id).where(
            ChatMessage.deleted_at.is_(None),
            ~cast(ChatMessage.hidden_for, JSONB).contains([uid]))))
        where.append(ChatMessageIndex.room_id.in_(select(ChatMember.room_id)
            .join(ChatRoom, ChatRoom.id == ChatMember.room_id).where(
                ChatMember.user_id == account_id, ChatMember.left_at.is_(None),
                ChatRoom.deleted_at.is_(None))))
    if room_ids:
        where.append(ChatMessageIndex.room_id.in_(room_ids))
    if sender:
        where.append(ChatMessageIndex.sender_uid == sender)
    if after is not None:
        where.append(ChatMessageIndex.sent_at >= after)
    if before is not None:
        where.append(ChatMessageIndex.sent_at <= before)

    total = await db.scalar(
        select(func.count()).select_from(ChatMessageIndex).where(*where)
    )
    rows = (
        await db.scalars(
            select(ChatMessageIndex)
            .where(*where)
            .order_by(ChatMessageIndex.sent_at.desc())
            .offset(offset)
            .limit(take)
        )
    ).all()
    groups: dict[str, dict[str, Any]] = {}
    for row in rows:
        group = groups.setdefault(
            row.room_id, {"room": row.room_json, "messages": []}
        )
        group["messages"].append(row.message_json)
    return list(groups.values()), int(total or 0)


async def require_call_manager(
    db: AsyncSession,
    room_id: str,
    user_id: uuid.UUID,
    *,
    is_admin: bool,
) -> None:
    """通话发起人或平台管理员才能管理当前通话。"""
    row = await _active_call(db, room_id)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "no active call")
    if not is_admin and row.created_by != user_id:
        raise BizError(CommonErr.FORBIDDEN, "仅通话发起人可管理参与者")


async def invite_to_call(
    db: AsyncSession,
    room_id: str,
    *,
    inviter_id: uuid.UUID,
    invitee_id: uuid.UUID,
) -> None:
    """通话邀请：给被邀请者落一条站内通知（实时推送由通知域负责）。

    payload 带 ``call_id``/``caller_id``：桌面端把这条通知还原成来电面板，
    只靠 ``room_id`` 既无法去重也拿不到发起人。
    """
    from app.ports import notification as notification_port

    call = await _active_call(db, room_id)
    await notification_port.create(
        db,
        user_id=invitee_id,
        type="call_invited",
        payload={
            "room_id": room_id,
            "call_id": call.call_id if call else "",
            "caller_id": str(inviter_id),
        },
        actor_id=inviter_id,
    )
    await db.flush()


async def end_call(db: AsyncSession, room_id: str) -> None:
    row = await _active_call(db, room_id)
    if row is None:
        return
    row.ended_at = now_iso()
    await db.flush()
    await _livekit_twirp(
        "DeleteRoom",
        {"room": f"call:{row.call_id}"},
        room_name=f"call:{row.call_id}",
    )


async def set_participant_publish(
    db: AsyncSession, room_id: str, identity: str, *, enabled: bool
) -> None:
    row = await _active_call(db, room_id)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "no active call")
    room_name = f"call:{row.call_id}"
    await _livekit_twirp(
        "UpdateParticipant",
        {
            "room": room_name,
            "identity": identity,
            "permission": {
                "canPublish": enabled,
                "canSubscribe": True,
                "canPublishData": enabled,
            },
        },
        room_name=room_name,
    )


async def kick_participant(
    db: AsyncSession, room_id: str, identity: str
) -> None:
    row = await _active_call(db, room_id)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "no active call")
    room_name = f"call:{row.call_id}"
    await _livekit_twirp(
        "RemoveParticipant",
        {"room": room_name, "identity": identity},
        room_name=room_name,
    )
