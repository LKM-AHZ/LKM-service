"""账户增强域：桌面端 ``/stargate`` 账户增强兼容面。

看板、状态、社会信用、操作日志、处罚、从属咒语、联系人、连接、NFC 护照与徽章清单；
出参按 ``solar_network_sdk`` 的 ``Sn*`` 模型逐字兼容（裸 JSON，分页总数放 ``X-Total``）。
"""

from __future__ import annotations

import uuid
from typing import Any

_exported_routers: list[Any] | None = None


def badge_rows(user_id: uuid.UUID, level: int) -> list[dict[str, Any]]:
    """按等级里程碑生成账号徽章（供账号读面组装 payload 复用）。"""
    from app.modules.accounts.service import badge_rows as impl

    return impl(user_id, level)


async def credit_balance(db: Any, user_id: uuid.UUID) -> float:
    """社会信用余额（账号快照读面复用）。"""
    from app.modules.accounts.service import credit_balance as impl

    return await impl(db, user_id)


def credit_level(balance: float) -> int:
    """社会信用分档。"""
    from app.modules.accounts.service import credit_level as impl

    return impl(balance)


def __getattr__(name: str) -> Any:
    global _exported_routers
    if name == "ROUTERS":
        if _exported_routers is None:
            from app.modules.accounts.developer import router as developer_router
            from app.modules.accounts.landing import router as landing_router
            from app.modules.accounts.presence import router as presence_router
            from app.modules.accounts.router import develop_router, router

            _exported_routers = [
                router,
                develop_router,
                landing_router,
                presence_router,
                developer_router,
            ]
        return _exported_routers
    if name == "GRAPHQL":
        return []
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


async def status_history(
    db: Any, user_id: uuid.UUID, start: Any, end: Any
) -> list[dict[str, Any]]:
    from app.modules.accounts.presence import status_history as impl

    return await impl(db, user_id, start, end)
