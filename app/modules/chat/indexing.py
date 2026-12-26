"""Plaintext search snapshots; encrypted payloads are never decrypted or indexed."""

import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import now_iso
from app.modules.chat.models import (
    ChatMember,
    ChatMessage,
    ChatMessageIndex,
    ChatRoom,
    ChatRoomMls,
)
from app.modules.chat.service import account_json


async def index_message(db: AsyncSession, event: ChatMessage) -> None:
    room = await db.scalar(
        select(ChatRoom).where(ChatRoom.id == event.room_id).with_for_update()
    )
    if not room or room.deleted_at:
        return
    event_meta = event.payload.get("x_meta") or {}
    target_id = event_meta.get("message_id") if isinstance(event_meta, dict) else None
    row = (
        await db.get(ChatMessage, target_id)
        if event.kind != "message" and target_id
        else event
    )
    if not row or row.room_id != room.id or row.kind != "message":
        return
    if row.deleted_at:
        await db.execute(
            delete(ChatMessageIndex).where(
                ChatMessageIndex.room_id == room.id,
                ChatMessageIndex.message_id == row.id,
            )
        )
        return
    mls = await db.get(ChatRoomMls, room.id)
    if mls and mls.encryption_mode > 0:
        return
    payload = dict(row.payload)
    meta = payload.get("x_meta") or {}
    if not isinstance(meta, dict) or any(k.startswith("e2ee_") for k in meta):
        return
    edits = list(
        (
            await db.scalars(
                select(ChatMessage)
                .where(
                    ChatMessage.room_id == room.id,
                    ChatMessage.seq > row.seq,
                    ChatMessage.kind == "edit",
                    ChatMessage.payload["x_meta"]["message_id"].as_string() == row.id,
                )
                .order_by(ChatMessage.seq)
            )
        ).all()
    )
    for edit in edits:
        edit_meta = edit.payload.get("x_meta") or {}
        if not isinstance(edit_meta, dict) or any(
            k.startswith("e2ee_") for k in edit_meta
        ):
            return
        if edit.payload.get("x_type") == "messages.update":
            payload["txt"] = edit.payload.get("txt", payload.get("txt"))
    if not isinstance(payload.get("txt"), str):
        return
    sender = await db.get(ChatMember, (room.id, row.sender_id))
    uid = sender.user_id if sender else uuid.UUID(int=0)
    account = account_json(
        {
            "user_id": uid,
            "username": row.sender_id,
            "nickname": None,
            "avatar": None,
            "account_level": "member",
            "chat_uid": row.sender_id,
            "created_at": row.created_at,
            "updated_at": row.created_at,
        },
        "",
    )
    stamp = row.created_at.isoformat()
    member = {
        "id": row.sender_id,
        "account_id": row.sender_id,
        "account": account,
        "chat_room_id": room.id,
        "created_at": stamp,
        "updated_at": stamp,
        "notify": 3,
        "nick": None,
    }
    snapshot: dict[str, Any] = {
        "id": row.id,
        "chat_room_id": room.id,
        "sender_id": row.sender_id,
        "sender": member,
        "created_at": stamp,
        "updated_at": stamp,
        "type": payload.get("x_type", "text"),
        "content": payload["txt"],
        "meta": meta,
        "client_message_id": payload.get("x_client_message_id"),
        "thread_id": payload.get("x_thread_id"),
        "replied_message_id": payload.get("x_replied_message_id"),
        "forwarded_message_id": payload.get("x_forwarded_message_id"),
    }
    room_snapshot = {
        "id": room.id,
        "name": room.public.get("fn"),
        "description": room.public.get("note"),
        "type": 1 if room.type == "direct" else 0,
        "is_public": room.is_public,
        "account_id": room.owner_id,
        "created_at": room.created_at.isoformat(),
        "updated_at": room.created_at.isoformat(),
    }
    recipients = list(
        (
            await db.scalars(
                select(ChatMember).where(
                    ChatMember.room_id == room.id,
                    ChatMember.left_at.is_(None),
                )
            )
        ).all()
    )
    for recipient in recipients:
        values = dict(
            account_id=recipient.user_id,
            room_id=room.id,
            message_id=row.id,
            sender_uid=row.sender_id,
            content=payload["txt"],
            sent_at=row.created_at,
            message_json=snapshot,
            room_json=room_snapshot,
            updated_at=now_iso(),
        )
        statement = insert(ChatMessageIndex).values(**values)
        await db.execute(
            statement.on_conflict_do_update(
                constraint="uq_chat_message_index_slot", set_=values
            )
        )
