"""Chat membership without coupling file storage to chat models."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.ports.registry import get


async def is_member(db: AsyncSession, room_id: str, user_id: uuid.UUID) -> bool:
    return await get("chat_access").is_member(db, room_id, user_id)
