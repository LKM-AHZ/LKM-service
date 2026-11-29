"""登录会话实现（auth 库权威）：refresh_tokens 的只读列表与撤销。

业务侧经 ``core.ports.auth_sessions`` 调用；本文件只在 auth 进程/同进程装配内
被 ``auth.ports_impl`` 引用。
"""

from __future__ import annotations

import contextlib
import datetime
import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from auth.models import RefreshToken


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


async def list_sessions(
    db: AsyncSession, user_id: uuid.UUID, *, offset: int = 0, limit: int = 50
) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(RefreshToken)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.revoked_at.is_(None),
            )
            .order_by(RefreshToken.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return [
        {
            "id": str(row.id),
            "kind": row.kind,
            "client_id": row.client_id,
            "scopes": list(row.scopes or []),
            "active_roles": list(row.active_roles or []),
            "created_at": row.created_at,
            "expires_at": row.expires_at,
            "revoked_at": row.revoked_at,
        }
        for row in rows
    ]


async def revoke_session(
    db: AsyncSession, user_id: uuid.UUID, session_id: str
) -> bool:
    try:
        parsed = uuid.UUID(session_id)
    except ValueError:
        return False
    row = await db.get(RefreshToken, parsed)
    if row is None or row.user_id != user_id:
        return False
    if row.revoked_at is None:
        row.revoked_at = _now()
        await db.flush()
    return True


async def revoke_other_sessions(
    db: AsyncSession, user_id: uuid.UUID, *, keep_id: str | None = None
) -> int:
    stmt = update(RefreshToken).where(
        RefreshToken.user_id == user_id,
        RefreshToken.revoked_at.is_(None),
    )
    if keep_id:
        with contextlib.suppress(ValueError):
            stmt = stmt.where(RefreshToken.id != uuid.UUID(keep_id))
    result = await db.execute(stmt.values(revoked_at=_now()))
    await db.flush()
    return int(result.rowcount or 0)
