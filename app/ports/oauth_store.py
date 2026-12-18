"""OAuth 授权记录端口：auth 库的 ``oauth_grants`` / ``oauth_clients`` 是权威。

业务侧「已授权应用」页经 :func:`core.ports.audit.new_auth_session` 开 auth 库会话后
调用本端口；所有函数都要求调用方持有 **auth 库会话**。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ports.registry import get


async def list_user_grants(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    offset: int = 0,
    limit: int = 50,
    type: int | None = None,
) -> list[dict[str, Any]]:
    return await get("oauth_store").list_user_grants(
        db, user_id, offset=offset, limit=limit, type=type
    )


async def count_user_grants(
    db: AsyncSession, user_id: uuid.UUID, *, type: int | None = None
) -> int:
    return await get("oauth_store").count_user_grants(db, user_id, type=type)


async def update_grant_scopes(
    db: AsyncSession, user_id: uuid.UUID, client_id: str, scopes: list[str]
) -> dict[str, Any] | None:
    return await get("oauth_store").update_grant_scopes(db, user_id, client_id, scopes)


async def delete_grant(db: AsyncSession, user_id: uuid.UUID, client_id: str) -> bool:
    return await get("oauth_store").delete_grant(db, user_id, client_id)
