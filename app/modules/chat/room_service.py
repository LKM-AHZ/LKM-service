"""Membership mutations serialize with sends and token issuance on the room row."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.modules.chat.message_service import identity, require_member
from app.modules.chat.models import ChatInvite, ChatMember, ChatReadCursor, ChatRoom
from app.modules.chat.realtime import enqueue_realtime
from app.ports import chat_identity
from app.ports_http.session import NO_AUTH_SESSION


def require_writes() -> None:
    if settings.chat_transport != "centrifugo" or not settings.chat_writes_enabled:
        raise BizError(CommonErr.UNAVAILABLE, "Chat writes are frozen")


def room_json(room: ChatRoom, cursor: ChatReadCursor | None = None) -> dict[str, Any]:
    return {"topic": room.id, "type": room.type, "public": room.public,
            "owner": room.owner_id, "seq": room.last_seq,
            "read": cursor.read_seq if cursor else 0,
            "created_at": room.created_at.isoformat()}


async def list_rooms(db: AsyncSession, user_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = (await db.execute(select(ChatRoom, ChatReadCursor).join(
        ChatMember, ChatMember.room_id == ChatRoom.id
    ).outerjoin(ChatReadCursor, (ChatReadCursor.room_id == ChatRoom.id) &
                (ChatReadCursor.account_id == ChatMember.account_id)).where(
        ChatMember.user_id == user_id, ChatMember.left_at.is_(None),
        ChatRoom.deleted_at.is_(None),
    ).order_by(ChatRoom.created_at, ChatRoom.id))).all()
    return [room_json(room, cursor) for room, cursor in rows]


async def create_room(
    db: AsyncSession, user_id: uuid.UUID, *, public: dict[str, Any],
    peer_id: str | None = None,
) -> ChatRoom:
    require_writes()
    uid = await identity(user_id)
    peer_user = None
    if peer_id:
        peer_id = peer_id if peer_id.startswith("usr") and len(peer_id) not in {11, 22} else f"usr{peer_id}"
        profiles = await chat_identity.profiles_by_tinode_uids(NO_AUTH_SESSION, [peer_id])
        if not profiles:
            raise BizError(CommonErr.NOT_FOUND, "Chat account not found")
        peer_user = uuid.UUID(str(profiles[0]["user_id"]))
        await identity(peer_user)
        if peer_user == user_id:
            raise BizError(CommonErr.INVALID_INPUT, "Cannot open direct chat with self")
        pair = ":".join(sorted([str(user_id), str(peer_user)]))
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"chat:direct:{pair}", 0))))
        # Imported topics retain Tinode's ids; reuse them before allocating a new id.
        other = ChatMember.__table__.alias("peer")
        old = await db.scalar(select(ChatRoom).join(ChatMember).join(
            other, (other.c.room_id == ChatRoom.id) & (other.c.user_id == peer_user)
        ).where(ChatRoom.type == "direct", ChatRoom.deleted_at.is_(None),
                ChatMember.user_id == user_id).limit(1))
        if old:
            for member in (await db.scalars(select(ChatMember).where(ChatMember.room_id == old.id))).all():
                member.left_at = None
            return old
        rid = "p2p" + hashlib.sha256(pair.encode()).hexdigest()[:40]
    else:
        rid = "grp" + uuid.uuid4().hex
    room = ChatRoom(id=rid, type="direct" if peer_id else "group", owner_id=uid,
                    public=public, is_public=public.get("is_public") is True, last_seq=0)
    db.add(room)
    await db.flush()
    db.add(ChatMember(room_id=rid, account_id=uid, user_id=user_id, role="owner"))
    if peer_user:
        db.add(ChatMember(room_id=rid, account_id=peer_id, user_id=peer_user, role="member"))
    await db.flush()
    await enqueue_realtime(db, room_id=rid, event="room", payload={"action": "created"})
    return room


async def join_room(db: AsyncSession, room_id: str, user_id: uuid.UUID) -> ChatRoom:
    require_writes()
    uid = await identity(user_id)
    room = await db.scalar(select(ChatRoom).where(ChatRoom.id == room_id).with_for_update())
    if room is None or room.deleted_at:
        raise BizError(CommonErr.NOT_FOUND)
    member = await db.get(ChatMember, (room_id, uid))
    if member and not member.left_at:
        return room
    invitation = await db.scalar(select(ChatInvite).where(
        ChatInvite.room_id == room_id, ChatInvite.invitee_id == user_id,
        ChatInvite.status == "pending",
    ).with_for_update().limit(1))
    if not room.is_public and not invitation:
        raise BizError(CommonErr.FORBIDDEN, "Room invitation required")
    if invitation:
        invitation.status, invitation.responded_at = "accepted", now_iso()
    if member:
        member.left_at, member.role = None, "member"
    else:
        db.add(ChatMember(room_id=room_id, account_id=uid, user_id=user_id, role="member"))
    await db.flush()
    await enqueue_realtime(db, room_id=room_id, event="member", payload={"action": "joined", "account_id": uid})
    return room


async def set_member(
    db: AsyncSession, room_id: str, actor: str, target: str, *, remove: bool,
) -> None:
    require_writes()
    room, manager = await require_member(db, room_id, actor, lock=True)
    target = target if target.startswith("usr") and len(target) not in {11, 22} else f"usr{target}"
    if manager.role not in {"owner", "admin"} and not (remove and actor == target):
        raise BizError(CommonErr.FORBIDDEN)
    existing = await db.get(ChatMember, (room_id, target))
    if target == room.owner_id:
        raise BizError(CommonErr.CONFLICT, "Transfer ownership before leaving")
    if room.type == "direct" and not remove:
        raise BizError(CommonErr.FORBIDDEN, "Direct chats have two members")
    if remove:
        if existing:
            existing.left_at = now_iso()
            await db.execute(update(ChatInvite).where(
                ChatInvite.room_id == room_id,
                ChatInvite.invitee_id == existing.user_id,
                ChatInvite.status.in_(["pending", "accepted"]),
            ).values(status="revoked", responded_at=existing.left_at))
            await enqueue_realtime(db, room_id=room_id, event="revoke", payload={"user_id": str(existing.user_id)})
    else:
        profiles = await chat_identity.profiles_by_tinode_uids(NO_AUTH_SESSION, [target])
        if not profiles:
            raise BizError(CommonErr.NOT_FOUND)
        user_id = uuid.UUID(str(profiles[0]["user_id"]))
        await identity(user_id)
        if existing:
            existing.left_at, existing.role = None, "member"
        else:
            db.add(ChatMember(room_id=room_id, account_id=target, user_id=user_id, role="member"))
    await db.flush()
    await enqueue_realtime(db, room_id=room_id, event="member", payload={"action": "removed" if remove else "joined", "account_id": target})
