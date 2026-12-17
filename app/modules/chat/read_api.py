"""Authoritative membership projection for cross-module attachment access."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatMember, ChatRoom


async def is_member(db: AsyncSession, room_id: str, user_id: uuid.UUID) -> bool:
    return bool(
        await db.scalar(
            select(ChatMember.room_id)
            .join(ChatRoom, ChatRoom.id == ChatMember.room_id)
            .where(
                ChatMember.room_id == room_id,
                ChatMember.user_id == user_id,
                ChatMember.left_at.is_(None),
                ChatRoom.deleted_at.is_(None),
            )
            .limit(1)
        )
    )
