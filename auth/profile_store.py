"""账户展示资料的权威写（auth 库）：展示徽章与激活时刻。

只做最小写面：``profiles.active_badge``（SnAccountBadge JSON）与 ``users.activated_at``。
读侧走 ``UserSnapshot``，无需业务侧再查 auth 表。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from auth.models import Profile, User
from core.db.base import now_iso


async def set_active_badge(
    db: AsyncSession,
    user_id: uuid.UUID,
    badge: dict[str, Any] | None,
) -> bool:
    result = await db.execute(
        update(Profile)
        .where(Profile.user_id == user_id)
        .values(active_badge=badge)
        .execution_options(synchronize_session=False)
    )
    await db.flush()
    return bool(getattr(result, "rowcount", 0))


async def activate_account(
    db: AsyncSession, user_id: uuid.UUID
) -> datetime.datetime | None:
    """首次激活写时间戳；重复调用保留原值。"""
    await db.execute(
        update(User)
        .where(User.id == user_id, User.activated_at.is_(None))
        .values(activated_at=now_iso())
        .execution_options(synchronize_session=False)
    )
    await db.flush()
    return await db.scalar(select(User.activated_at).where(User.id == user_id))
