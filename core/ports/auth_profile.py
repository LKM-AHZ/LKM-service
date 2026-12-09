"""账户资料写端口：展示徽章与账号激活状态（auth 库权威）。

业务侧只能经本端口改 ``profiles.active_badge`` / ``users.activated_at``；调用方须持有
**auth 库会话**（与 ``auth_sessions`` 同一装法）。写入后由业务路由失效用户快照缓存，
让所有 ``/stargate/accounts/*`` 读到的都是新值。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from core.ports.registry import get


async def set_active_badge(
    db: AsyncSession,
    user_id: uuid.UUID,
    badge: dict[str, Any] | None,
) -> bool:
    """写入/清除用户展示徽章；用户不存在返回 False。"""
    return await get("auth_profile").set_active_badge(db, user_id, badge)


async def activate_account(
    db: AsyncSession, user_id: uuid.UUID
) -> datetime.datetime | None:
    """幂等写入账号激活时刻（已有则保留首次值）；返回权威激活时刻。"""
    return await get("auth_profile").activate_account(db, user_id)
