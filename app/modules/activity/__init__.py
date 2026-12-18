"""活动域：桌面 ``/pulsar/*`` 兼容面（在线会话、播放记录、收藏/作品状态、目录、评价）。

出参按桌面手写的 ``Pulsar*`` 模型逐字兼容（裸 JSON，snake_case）。模块名取 ``activity``
而非 ``pulsar``：后者在本仓库指消息总线，容易混淆。
"""

from __future__ import annotations

from typing import Any

_exported_routers: list[Any] | None = None


def __getattr__(name: str) -> Any:
    global _exported_routers
    if name == "ROUTERS":
        if _exported_routers is None:
            from app.modules.activity.router import router

            _exported_routers = [router]
        return _exported_routers
    if name == "GRAPHQL":
        return []
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


async def public_activities(db: Any, ids: Any) -> Any:
    from sqlalchemy import select

    from app.db.base import now_iso
    from app.modules.activity.models import ActivitySession
    from app.modules.activity.service import session_json

    result = {}
    rows = (
        await db.scalars(
            select(ActivitySession)
            .where(
                ActivitySession.account_id.in_(ids),
                ActivitySession.ended_at.is_(None),
                ActivitySession.lease_expires_at > now_iso(),
                ActivitySession.visibility == 1,
            )
            .order_by(ActivitySession.started_at.desc())
        )
    ).all()
    for row in rows:
        result.setdefault(row.account_id, []).append(session_json(row))
    return result
