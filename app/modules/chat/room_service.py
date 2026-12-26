"""Membership mutations serialize with sends and token issuance on the room row."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.modules.chat import roles
from app.modules.chat.message_service import identity, require_member
from app.modules.chat.models import ChatInvite, ChatMember, ChatReadCursor, ChatRoom
from app.modules.chat.realtime import enqueue_realtime
from app.ports import chat_identity
from app.ports_http.session import NO_AUTH_SESSION


def room_json(room: ChatRoom, cursor: ChatReadCursor | None = None) -> dict[str, Any]:
    return {
        "topic": room.id,
        "type": room.type,
        "public": room.public,
        "owner": room.owner_id,
        "seq": room.last_seq,
        "read": cursor.read_seq if cursor else 0,
        "max_members": room.max_members,
        "room_number": room.room_number,
        "announcement": room.announcement,
        "announcement_updated_at": (
            room.announcement_updated_at.isoformat()
            if room.announcement_updated_at
            else None
        ),
        "announcement_author": room.announcement_author_id,
        "mute_all": room.mute_all,
        "created_at": room.created_at.isoformat(),
    }


async def member_count(db: AsyncSession, room_id: str) -> int:
    return (
        await db.scalar(
            select(func.count())
            .select_from(ChatMember)
            .where(ChatMember.room_id == room_id, ChatMember.left_at.is_(None))
        )
        or 0
    )


async def require_capacity(
    db: AsyncSession, room: ChatRoom, *, adding: int = 1
) -> None:
    """房间未满才放行；调用方必须已持有房间行锁，否则并发入群会超卖。"""
    if room.type == "direct":
        return
    current = await member_count(db, room.id)
    if current + adding > room.max_members:
        raise BizError(
            CommonErr.CONFLICT,
            f"Room is full ({current}/{room.max_members} members)",
        )


async def list_rooms(db: AsyncSession, user_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(ChatRoom, ChatReadCursor)
            .join(ChatMember, ChatMember.room_id == ChatRoom.id)
            .outerjoin(
                ChatReadCursor,
                (ChatReadCursor.room_id == ChatRoom.id)
                & (ChatReadCursor.account_id == ChatMember.account_id),
            )
            .where(
                ChatMember.user_id == user_id,
                ChatMember.left_at.is_(None),
                ChatRoom.deleted_at.is_(None),
            )
            .order_by(ChatRoom.created_at, ChatRoom.id)
        )
    ).all()
    return [room_json(room, cursor) for room, cursor in rows]


async def create_room(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    public: dict[str, Any],
    peer_id: str | None = None,
) -> ChatRoom:
    uid = await identity(user_id)
    peer_user = None
    if peer_id:
        profiles = await chat_identity.profiles_by_chat_uids(NO_AUTH_SESSION, [peer_id])
        if not profiles:
            raise BizError(CommonErr.NOT_FOUND, "Chat account not found")
        peer_user = uuid.UUID(str(profiles[0]["user_id"]))
        await identity(peer_user)
        if peer_user == user_id:
            raise BizError(CommonErr.INVALID_INPUT, "Cannot open direct chat with self")
        pair = ":".join(sorted([str(user_id), str(peer_user)]))
        await db.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended(f"chat:direct:{pair}", 0)
                )
            )
        )
        # 搬迁进来的房间沿用原 topic id；先复用，再分配新 id。
        other = ChatMember.__table__.alias("peer")
        old = await db.scalar(
            select(ChatRoom)
            .join(ChatMember)
            .join(
                other, (other.c.room_id == ChatRoom.id) & (other.c.user_id == peer_user)
            )
            .where(
                ChatRoom.type == "direct",
                ChatRoom.deleted_at.is_(None),
                ChatMember.user_id == user_id,
            )
            .limit(1)
        )
        if old:
            for member in (
                await db.scalars(select(ChatMember).where(ChatMember.room_id == old.id))
            ).all():
                member.left_at = None
            return old
        rid = "p2p" + hashlib.sha256(pair.encode()).hexdigest()[:40]
    else:
        rid = "grp" + uuid.uuid4().hex
    room = ChatRoom(
        id=rid,
        type="direct" if peer_id else "group",
        owner_id=uid,
        public=public,
        is_public=public.get("is_public") is True,
        last_seq=0,
    )
    if not peer_id:
        # 群号只给群聊；序列保证不撞号，唯一索引兜住任何异常路径。
        room.room_number = await db.scalar(select(func.nextval("chat_room_number_seq")))
    db.add(room)
    await db.flush()
    db.add(ChatMember(room_id=rid, account_id=uid, user_id=user_id, role="owner"))
    if peer_user:
        db.add(
            ChatMember(
                room_id=rid, account_id=peer_id, user_id=peer_user, role="member"
            )
        )
    await db.flush()
    await enqueue_realtime(db, room_id=rid, event="room", payload={"action": "created"})
    return room


async def join_room(db: AsyncSession, room_id: str, user_id: uuid.UUID) -> ChatRoom:
    uid = await identity(user_id)
    room = await db.scalar(
        select(ChatRoom).where(ChatRoom.id == room_id).with_for_update()
    )
    if room is None or room.deleted_at:
        raise BizError(CommonErr.NOT_FOUND)
    member = await db.get(ChatMember, (room_id, uid))
    if member and not member.left_at:
        return room
    invitation = await db.scalar(
        select(ChatInvite)
        .where(
            ChatInvite.room_id == room_id,
            ChatInvite.invitee_id == user_id,
            ChatInvite.status == "pending",
        )
        .with_for_update()
        .limit(1)
    )
    if not room.is_public and not invitation:
        raise BizError(CommonErr.FORBIDDEN, "Room invitation required")
    await require_capacity(db, room)
    if invitation:
        invitation.status, invitation.responded_at = "accepted", now_iso()
    if member:
        member.left_at, member.role = None, "member"
    else:
        db.add(
            ChatMember(room_id=room_id, account_id=uid, user_id=user_id, role="member")
        )
    await db.flush()
    await enqueue_realtime(
        db,
        room_id=room_id,
        event="member",
        payload={"action": "joined", "account_id": uid},
    )
    return room


async def set_member(
    db: AsyncSession,
    room_id: str,
    actor: str,
    target: str,
    *,
    remove: bool,
) -> None:
    room, manager = await require_member(db, room_id, actor, lock=True)
    if not roles.is_manager(manager.role) and not (remove and actor == target):
        raise BizError(CommonErr.FORBIDDEN)
    existing = await db.get(ChatMember, (room_id, target))
    # 层级检查排在群主保护之前：管理员踢群主是越权（403），不是「先转让」的业务
    # 冲突（409）；后者只该在群主自己想退群时出现。
    if remove and actor != target and existing is not None and not existing.left_at:
        roles.require_can_manage(manager.role, existing.role, action="remove")
    if target == room.owner_id:
        raise BizError(CommonErr.CONFLICT, "Transfer ownership before leaving")
    if room.type == "direct" and not remove:
        raise BizError(CommonErr.FORBIDDEN, "Direct chats have two members")
    if not remove and (existing is None or existing.left_at):
        await require_capacity(db, room)
    if remove:
        if existing:
            existing.left_at = now_iso()
            await db.execute(
                update(ChatInvite)
                .where(
                    ChatInvite.room_id == room_id,
                    ChatInvite.invitee_id == existing.user_id,
                    ChatInvite.status.in_(["pending", "accepted"]),
                )
                .values(status="revoked", responded_at=existing.left_at)
            )
            await enqueue_realtime(
                db,
                room_id=room_id,
                event="revoke",
                payload={"user_id": str(existing.user_id)},
            )
    else:
        profiles = await chat_identity.profiles_by_chat_uids(NO_AUTH_SESSION, [target])
        if not profiles:
            raise BizError(CommonErr.NOT_FOUND)
        user_id = uuid.UUID(str(profiles[0]["user_id"]))
        await identity(user_id)
        if existing:
            existing.left_at, existing.role = None, "member"
        else:
            db.add(
                ChatMember(
                    room_id=room_id, account_id=target, user_id=user_id, role="member"
                )
            )
    await db.flush()
    await enqueue_realtime(
        db,
        room_id=room_id,
        event="member",
        payload={"action": "removed" if remove else "joined", "account_id": target},
    )


async def set_member_role(
    db: AsyncSession,
    room_id: str,
    actor: str,
    target: str,
    role: str,
) -> ChatMember:
    """升降级管理员。只有群主能任命/罢免管理员。"""
    if role not in roles.ASSIGNABLE_ROLES:
        raise BizError(CommonErr.INVALID_INPUT, "Role must be admin or member")
    room, manager = await require_member(db, room_id, actor, lock=True)
    if manager.role != roles.OWNER:
        raise BizError(CommonErr.FORBIDDEN, "Only the owner can change roles")
    if room.type == "direct":
        raise BizError(CommonErr.FORBIDDEN, "Direct chats have no roles")
    if target == room.owner_id:
        raise BizError(CommonErr.CONFLICT, "Transfer ownership instead")
    existing = await db.get(ChatMember, (room_id, target))
    if existing is None or existing.left_at:
        raise BizError(CommonErr.NOT_FOUND, "Member not found")
    existing.role = role
    await db.flush()
    await enqueue_realtime(
        db,
        room_id=room_id,
        event="member",
        payload={"action": "role", "account_id": target, "role": role},
    )
    return existing


async def transfer_ownership(
    db: AsyncSession,
    room_id: str,
    actor: str,
    target: str,
) -> ChatRoom:
    """把群主身份转给 ``target``；原群主降为管理员，保留管理能力。"""
    room, manager = await require_member(db, room_id, actor, lock=True)
    if manager.role != roles.OWNER:
        raise BizError(CommonErr.FORBIDDEN, "Only the owner can transfer ownership")
    if room.type == "direct":
        raise BizError(CommonErr.FORBIDDEN, "Direct chats have no owner")
    if target == actor:
        raise BizError(CommonErr.INVALID_INPUT, "Already the owner")
    existing = await db.get(ChatMember, (room_id, target))
    if existing is None or existing.left_at:
        raise BizError(CommonErr.NOT_FOUND, "Member not found")
    manager.role, existing.role = roles.ADMIN, roles.OWNER
    room.owner_id = target
    await db.flush()
    await enqueue_realtime(
        db,
        room_id=room_id,
        event="member",
        payload={"action": "owner", "account_id": target, "role": roles.OWNER},
    )
    return room


#: 群公告长度上限；公告要能在房间顶部一屏内读完，再长就没有横幅意义了。
ANNOUNCEMENT_MAX_LENGTH = 2000


async def set_announcement(
    db: AsyncSession,
    room_id: str,
    actor: str,
    text: str | None,
) -> ChatRoom:
    """发布或撤下群公告。群主与管理员可操作，私聊没有公告。"""
    room, manager = await require_member(db, room_id, actor, lock=True)
    if not roles.is_manager(manager.role):
        raise BizError(CommonErr.FORBIDDEN, "Only managers can edit the announcement")
    if room.type == "direct":
        raise BizError(CommonErr.FORBIDDEN, "Direct chats have no announcement")
    cleaned = (text or "").strip()
    if len(cleaned) > ANNOUNCEMENT_MAX_LENGTH:
        raise BizError(
            CommonErr.INVALID_INPUT,
            f"Announcement exceeds {ANNOUNCEMENT_MAX_LENGTH} characters",
        )
    # 空串等同撤下：清掉正文与作者，避免残留「谁改的」指向已不存在的公告。
    room.announcement = cleaned or None
    room.announcement_author_id = actor if cleaned else None
    room.announcement_updated_at = now_iso() if cleaned else None
    await db.flush()
    await enqueue_realtime(
        db,
        room_id=room_id,
        event="room",
        payload={"action": "announcement"},
    )
    return room


async def set_mute_all(
    db: AsyncSession,
    room_id: str,
    actor: str,
    *,
    enabled: bool,
) -> ChatRoom:
    """全员禁言开关。打开后普通成员不能发言，群主与管理员不受影响。"""
    room, manager = await require_member(db, room_id, actor, lock=True)
    if not roles.is_manager(manager.role):
        raise BizError(CommonErr.FORBIDDEN, "Only managers can mute the room")
    if room.type == "direct":
        raise BizError(CommonErr.FORBIDDEN, "Direct chats cannot be muted")
    room.mute_all = enabled
    await db.flush()
    await enqueue_realtime(
        db,
        room_id=room_id,
        event="room",
        payload={"action": "mute_all", "enabled": enabled},
    )
    return room


def _like_escape(raw: str) -> str:
    """转义 ILIKE 通配符，让用户输入的 ``%``/``_`` 按字面量匹配。"""
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def search_public_rooms(
    db: AsyncSession,
    *,
    query: str,
    self_uid: str,
    offset: int = 0,
    take: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    """按群号（纯数字）或群名搜索公开房间。

    只回公开房间：私密房间即使知道群号也不出现在结果里，否则群号就成了枚举
    私密房间的入口。已加入的房间照常返回，由客户端决定是否再显示「加入」。
    """
    cleaned = query.strip()
    if not cleaned:
        return [], 0
    base = select(ChatRoom).where(
        ChatRoom.is_public.is_(True),
        ChatRoom.deleted_at.is_(None),
        ChatRoom.type != "direct",
    )
    if cleaned.isdigit():
        # 群号是精确匹配：数字串不会和群名混淆，不做模糊。
        base = base.where(ChatRoom.room_number == int(cleaned))
    else:
        base = base.where(
            ChatRoom.public["fn"]
            .as_string()
            .ilike(f"%{_like_escape(cleaned)}%", escape="\\")
        )
    total = await db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = list(
        (
            await db.scalars(
                base.order_by(ChatRoom.created_at.desc(), ChatRoom.id)
                .offset(offset)
                .limit(take)
            )
        ).all()
    )
    if not rows:
        return [], total
    room_ids = [room.id for room in rows]
    counts = dict(
        (
            await db.execute(
                select(ChatMember.room_id, func.count())
                .where(ChatMember.room_id.in_(room_ids), ChatMember.left_at.is_(None))
                .group_by(ChatMember.room_id)
            )
        ).all()
    )
    joined = set(
        (
            await db.scalars(
                select(ChatMember.room_id).where(
                    ChatMember.room_id.in_(room_ids),
                    ChatMember.account_id == self_uid,
                    ChatMember.left_at.is_(None),
                )
            )
        ).all()
    )
    return [
        {
            **room_json(room),
            "member_count": counts.get(room.id, 0),
            "is_member": room.id in joined,
        }
        for room in rows
    ], total
