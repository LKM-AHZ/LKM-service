"""登录会话端口：auth 库的 refresh_tokens 是会话权威，业务侧只读/撤销。

桌面「设备与会话」页要从 LKM 读真实会话；refresh_tokens 在 auth 库，业务进程经
:func:`core.ports.audit.new_auth_session` 开库会话后调用本端口。所有函数都要求
调用方持有 **auth 库会话**。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from core.ports.registry import get


async def list_sessions(
    db: AsyncSession, user_id: uuid.UUID, *, offset: int = 0, limit: int = 50
) -> list[dict[str, Any]]:
    """未撤销的 refresh token（每条视为一个登录会话/设备）。"""
    return await get("auth_sessions").list_sessions(
        db, user_id, offset=offset, limit=limit
    )


async def revoke_session(
    db: AsyncSession, user_id: uuid.UUID, session_id: str
) -> bool:
    return await get("auth_sessions").revoke_session(db, user_id, session_id)


async def revoke_other_sessions(
    db: AsyncSession, user_id: uuid.UUID, *, keep_id: str | None = None
) -> int:
    return await get("auth_sessions").revoke_other_sessions(
        db, user_id, keep_id=keep_id
    )
