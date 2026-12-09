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
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    offset: int = 0,
    limit: int = 50,
    type: int | None = None,
    client_id: str | None = None,
    include_children: bool = True,
    current_hash: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """未撤销会话分页 ``(rows, total)``。

    ``include_children=False`` 时只回根会话（无父会话）；显式按类型/客户端过滤时
    不过滤层级——过滤是搜索，不是树浏览。
    """
    return await get("auth_sessions").list_sessions(
        db,
        user_id,
        offset=offset,
        limit=limit,
        type=type,
        client_id=client_id,
        include_children=include_children,
        current_hash=current_hash,
    )


async def list_session_children(
    db: AsyncSession,
    user_id: uuid.UUID,
    parent_id: str,
    *,
    offset: int = 0,
    limit: int = 50,
    current_hash: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """某个父会话的直接子会话分页 ``(rows, total)``。"""
    return await get("auth_sessions").list_session_children(
        db,
        user_id,
        parent_id,
        offset=offset,
        limit=limit,
        current_hash=current_hash,
    )


async def list_devices(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    offset: int = 0,
    limit: int = 50,
    current_hash: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """按 ``device_id`` 聚合的设备分页 ``(devices, total)``；每台设备含自己的会话。"""
    return await get("auth_sessions").list_devices(
        db,
        user_id,
        offset=offset,
        limit=limit,
        current_hash=current_hash,
    )


async def revoke_session(
    db: AsyncSession, user_id: uuid.UUID, session_id: str
) -> bool:
    return await get("auth_sessions").revoke_session(db, user_id, session_id)


async def revoke_other_sessions(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    keep_hash: str | None = None,
) -> int:
    """撤销除当前会话外的全部会话；``keep_hash`` 是当前 access token 的 ``rt_hash``。"""
    return await get("auth_sessions").revoke_other_sessions(
        db, user_id, keep_hash=keep_hash
    )


async def revoke_device(
    db: AsyncSession, user_id: uuid.UUID, device_id: str
) -> int:
    """撤销一台设备名下的全部会话，返回撤销条数。"""
    return await get("auth_sessions").revoke_device(db, user_id, device_id)


async def revoke_other_devices(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    keep_hash: str | None = None,
) -> int:
    """撤销除当前设备外的全部设备；``keep_hash`` 用于定位当前设备。"""
    return await get("auth_sessions").revoke_other_devices(
        db, user_id, keep_hash=keep_hash
    )


async def rename_device(
    db: AsyncSession, user_id: uuid.UUID, device_id: str, label: str
) -> bool:
    """给设备写自定义名称（同一设备的全部会话行同步）；设备不存在返回 False。"""
    return await get("auth_sessions").rename_device(db, user_id, device_id, label)
