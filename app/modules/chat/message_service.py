"""Transactional message ordering, ACL and cursor operations (no internal commits)."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.modules.chat.models import (
    ChatMember,
    ChatMemberState,
    ChatMessage,
    ChatReadCursor,
    ChatRoom,
)
from app.modules.chat.realtime import enqueue_realtime
from app.ports import chat_identity
from app.ports_http.session import NO_AUTH_SESSION


async def identity(user_id: uuid.UUID) -> str:
    if await chat_identity.get_active_ban(NO_AUTH_SESSION, user_id):
        raise BizError(CommonErr.FORBIDDEN, "Chat account is banned")
    uids = await chat_identity.resolve_uids(NO_AUTH_SESSION, [user_id])
    uid = uids.get(user_id)
    if not uid:
        raise BizError(CommonErr.CONFLICT, "Open the chat account endpoint first")
    return f"usr{uid}"


async def require_member(
    db: AsyncSession, room_id: str, account_id: str, *, lock: bool = False,
) -> tuple[ChatRoom, ChatMember]:
    stmt = select(ChatRoom).where(ChatRoom.id == room_id)
    if lock:
        stmt = stmt.with_for_update()
    room = await db.scalar(stmt)
    if room is None or room.deleted_at:
        raise BizError(CommonErr.NOT_FOUND, "Room does not exist")
    member = await db.get(ChatMember, (room_id, account_id))
    if member is None or member.left_at:
        raise BizError(CommonErr.FORBIDDEN, "Room membership required")
    return room, member


def message_json(row: ChatMessage, account_id: str | None = None) -> dict[str, Any]:
    hidden = account_id in (row.hidden_for or []) if account_id else False
    return {
        "id": row.id, "room_id": row.room_id, "sender_id": row.sender_id,
        "seq": row.seq, "kind": row.kind,
        "payload": {} if row.deleted_at or hidden else row.payload,
        "client_msg_id": row.client_msg_id,
        "created_at": row.created_at.isoformat(),
        "deleted_at": row.deleted_at.isoformat() if row.deleted_at else (row.created_at.isoformat() if hidden else None),
        "recalled_by": row.recalled_by,
    }


async def send_message(
    db: AsyncSession, *, room_id: str, sender_id: str, client_msg_id: str,
    payload: dict[str, Any], kind: str = "message",
) -> ChatMessage:
    if settings.chat_transport != "centrifugo" or not settings.chat_writes_enabled:
        raise BizError(CommonErr.UNAVAILABLE, "Chat writes are frozen")
    room, member = await require_member(db, room_id, sender_id, lock=True)
    old = await db.scalar(select(ChatMessage).where(
        ChatMessage.room_id == room_id, ChatMessage.sender_id == sender_id,
        ChatMessage.client_msg_id == client_msg_id,
    ))
    if old is not None:
        if not old.deleted_at and old.payload != payload:
            raise BizError(CommonErr.CONFLICT, "Idempotency key has different content")
        return old
    state = await db.get(ChatMemberState, (room_id, sender_id))
    if state and state.timeout_until and state.timeout_until > now_iso():
        raise BizError(CommonErr.FORBIDDEN, "Member is muted")
    if len(json.dumps(payload).encode()) > 64 * 1024:
        raise BizError(CommonErr.INVALID_INPUT, "Message exceeds 64 KiB")
    if not client_msg_id or len(client_msg_id) > 128:
        raise BizError(CommonErr.INVALID_INPUT, "client_msg_id is required")
    # Author-only edits/deletes; arbitrary event rows cannot mutate other authors.
    event_type = str(payload.get("x_type", "text"))
    meta = payload.get("x_meta") or {}
    owned_mutations = {"messages.update", "messages.delete", "messages.sync.file",
                       "messages.sync.finalize", "messages.sync.links", "edit", "delete"}
    pin_mutations = {"messages.pinned", "messages.unpinned"}
    reactions = {"messages.reaction.added", "messages.reaction.removed"}
    if event_type.startswith("messages.") and event_type not in owned_mutations | pin_mutations | reactions:
        raise BizError(CommonErr.INVALID_INPUT, "Unknown chat event type")
    if event_type in owned_mutations | pin_mutations | reactions:
        target_id = meta.get("message_id") if isinstance(meta, dict) else None
        target = await db.get(ChatMessage, target_id) if target_id else None
        if target is None or target.room_id != room_id:
            raise BizError(CommonErr.NOT_FOUND, "Referenced message not found")
        if target.deleted_at:
            raise BizError(CommonErr.CONFLICT, "Referenced message was deleted")
        if (
            event_type in owned_mutations
            and str(target.payload.get("x_type", "text")) in owned_mutations
        ):
            raise BizError(
                CommonErr.INVALID_INPUT, "Mutations must reference the original message"
            )
        if event_type in owned_mutations and target.sender_id != sender_id and member.role not in {"owner", "admin"}:
            raise BizError(CommonErr.FORBIDDEN)
        if event_type in pin_mutations and member.role not in {"owner", "admin"}:
            raise BizError(CommonErr.FORBIDDEN)
        if event_type in {"messages.delete", "delete"}:
            target.deleted_at, target.recalled_by, target.payload = now_iso(), sender_id, {}
            target.legacy_head = None
            # Edits and attachment sync events carry their own copies of the
            # body. Retain their seq tombstones, redact every associated copy.
            await db.execute(update(ChatMessage).where(
                ChatMessage.room_id == room_id,
                ChatMessage.payload["x_meta"]["message_id"].as_string() == target.id,
                ChatMessage.payload["x_type"].as_string().in_(owned_mutations),
            ).values(payload={}, legacy_head=None,
                     deleted_at=target.deleted_at, recalled_by=sender_id))
            from app.modules.chat.models import ChatMessageIndex, ChatMessagePin
            await db.execute(delete(ChatMessageIndex).where(ChatMessageIndex.room_id == room_id,
                ChatMessageIndex.message_id == target.id))
            await db.execute(delete(ChatMessagePin).where(ChatMessagePin.room_id == room_id,
                ChatMessagePin.message_id == target.id))
        elif event_type in owned_mutations:
            target.edited_at = now_iso()
        if kind != "recall":
            kind = "reaction" if event_type in reactions else ("pin" if event_type in pin_mutations else "edit")
    room.last_seq += 1
    row = ChatMessage(
        id=str(uuid.uuid4()), room_id=room_id, sender_id=sender_id,
        seq=room.last_seq, kind=kind, payload=payload, client_msg_id=client_msg_id,
    )
    db.add(row)
    await db.flush()
    # Re-read message on delivery so a queued pre-recall event cannot expose its body.
    await enqueue_realtime(db, room_id=room_id, event="message", payload={"message_id": row.id})
    if kind == "message":
        from app.bus.topics import RKEY_CHAT_PUSH
        from app.db.outbox import enqueue_outbox
        await enqueue_outbox(db, RKEY_CHAT_PUSH,
            {"fn": "push_chat_message", "args": [row.id]})
    return row


async def list_messages(
    db: AsyncSession, *, room_id: str, account_id: str,
    before_seq: int | None = None, after_seq: int | None = None, limit: int = 100,
) -> list[ChatMessage]:
    await require_member(db, room_id, account_id)
    stmt = select(ChatMessage).where(ChatMessage.room_id == room_id)
    if before_seq is not None:
        stmt = stmt.where(ChatMessage.seq < before_seq)
    if after_seq is not None:
        stmt = stmt.where(ChatMessage.seq > after_seq)
        stmt = stmt.order_by(ChatMessage.seq)
    else:
        stmt = stmt.order_by(ChatMessage.seq.desc())
    return list((await db.scalars(stmt.limit(max(1, min(limit, 500))))).all())


async def sync_rooms(
    db: AsyncSession, *, account_id: str, cursors: dict[str, int],
) -> dict[str, Any]:
    result = {}
    for room_id, seq in cursors.items():
        room, _ = await require_member(db, room_id, account_id)
        rows = await list_messages(db, room_id=room_id, account_id=account_id, after_seq=seq, limit=500)
        cursor = rows[-1].seq if rows else seq
        result[room_id] = {
            "messages": [message_json(row, account_id) for row in rows], "cursor": cursor,
            "has_more": cursor < room.last_seq, "last_seq": room.last_seq,
        }
    return result


async def mark_read(
    db: AsyncSession, *, room_id: str, account_id: str, seq: int,
) -> int:
    room, _ = await require_member(db, room_id, account_id, lock=True)
    if seq < 0 or seq > room.last_seq:
        raise BizError(CommonErr.INVALID_INPUT, "Read cursor outside room history")
    cursor = await db.get(ChatReadCursor, (room_id, account_id))
    if cursor is None:
        cursor = ChatReadCursor(room_id=room_id, account_id=account_id, read_seq=0)
        db.add(cursor)
    if seq > cursor.read_seq:
        cursor.read_seq = seq
        cursor.updated_at = now_iso()
        stamp = await db.scalar(select(ChatMessage.created_at).where(
            ChatMessage.room_id == room_id, ChatMessage.seq == seq))
        await enqueue_realtime(db, room_id=room_id, event="read", payload={
            "account_id": account_id, "seq": seq,
            "read_at": stamp.isoformat() if stamp else None})
    await db.flush()
    return cursor.read_seq


async def recall_message(
    db: AsyncSession, *, room_id: str, message_id: str, actor_id: str,
) -> ChatMessage:
    _, member = await require_member(db, room_id, actor_id, lock=True)
    row = await db.get(ChatMessage, message_id)
    if row is None or row.room_id != room_id:
        raise BizError(CommonErr.NOT_FOUND)
    if row.sender_id != actor_id and member.role not in {"owner", "admin"}:
        raise BizError(CommonErr.FORBIDDEN)
    if row.deleted_at is None:
        # Tombstone is retained in history; recall event receives its own seq,
        # allowing a device whose cursor passed the original to catch up.
        await send_message(db, room_id=room_id, sender_id=actor_id,
            client_msg_id="recall:" + hashlib.sha256(row.id.encode()).hexdigest(), kind="recall",
            payload={"x_type": "messages.delete", "x_meta": {"message_id": row.id}})
        row.deleted_at, row.recalled_by, row.payload = now_iso(), actor_id, {}
        row.legacy_head = None
        from app.modules.chat.models import ChatMessageIndex, ChatMessagePin
        await db.execute(delete(ChatMessageIndex).where(ChatMessageIndex.room_id == room_id,
            ChatMessageIndex.message_id == message_id))
        await db.execute(delete(ChatMessagePin).where(ChatMessagePin.room_id == room_id,
            ChatMessagePin.message_id == message_id))
        await db.flush()
    return row
