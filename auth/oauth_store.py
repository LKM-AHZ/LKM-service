"""用户 OAuth 授权记录读写（auth 库权威）。

``OAuthGrant`` 与 ``OAuthClient`` 都在 auth 库；业务侧「已授权应用」页经
``core.ports.oauth_store`` 调用本模块，调用方须持有 **auth 库会话**。
列表查询 join ``OAuthClient`` 带出客户端展示信息。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.models_oauth import OAuthClient, OAuthGrant


def _row(grant: OAuthGrant, client: OAuthClient | None) -> dict[str, Any]:
    return {
        "client_id": grant.client_id,
        "name": client.name if client is not None else grant.client_id,
        "description": client.description if client is not None else None,
        "website": client.website if client is not None else None,
        "picture_id": client.picture_id if client is not None else None,
        "scopes": list(grant.scopes or []),
        "created_at": grant.created_at,
        "updated_at": grant.updated_at,
    }


async def list_user_grants(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    offset: int = 0,
    limit: int = 50,
) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(OAuthGrant, OAuthClient)
            .join(OAuthClient, OAuthClient.client_id == OAuthGrant.client_id)
            .where(OAuthGrant.user_id == user_id)
            .order_by(OAuthGrant.updated_at.desc())
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return [_row(grant, client) for grant, client in rows]


async def count_user_grants(session: AsyncSession, user_id: uuid.UUID) -> int:
    total = await session.scalar(
        select(func.count())
        .select_from(OAuthGrant)
        .join(OAuthClient, OAuthClient.client_id == OAuthGrant.client_id)
        .where(OAuthGrant.user_id == user_id)
    )
    return int(total or 0)


async def update_grant_scopes(
    session: AsyncSession,
    user_id: uuid.UUID,
    client_id: str,
    scopes: list[str],
) -> dict[str, Any] | None:
    grant = await session.scalar(
        select(OAuthGrant).where(
            OAuthGrant.user_id == user_id,
            OAuthGrant.client_id == client_id,
        )
    )
    if grant is None:
        return None
    grant.scopes = list(scopes)
    await session.flush()
    return {"client_id": grant.client_id, "scopes": list(grant.scopes)}


async def delete_grant(
    session: AsyncSession, user_id: uuid.UUID, client_id: str
) -> bool:
    grant = await session.scalar(
        select(OAuthGrant).where(
            OAuthGrant.user_id == user_id,
            OAuthGrant.client_id == client_id,
        )
    )
    if grant is None:
        return False
    await session.delete(grant)
    await session.flush()
    return True
