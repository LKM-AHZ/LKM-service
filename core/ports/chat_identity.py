"""聊天身份端口：账号 ↔ Tinode uid、资料解析、用户搜索与聊天封禁。

实现在 auth 侧（``auth.chat_identity``），业务 ``chat`` 模块只对 core 说话。所有函数
都要求调用方持有 **auth 库会话**（业务进程经 ``core.ports.audit.new_auth_session`` 开）。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from core.ports.registry import get


async def search_users(
    db: AsyncSession, query: str | None, *, limit: int = 20
) -> list[dict[str, Any]]:
    """按用户名/昵称搜活跃账号；行内含 ``tinode_uid``（未开通聊天时为 None）。"""
    return await get("chat_identity").search_users(db, query, limit=limit)


async def profiles_by_tinode_uids(
    db: AsyncSession, tinode_uids: list[str]
) -> list[dict[str, Any]]:
    """按 Tinode uid 批量取 LKM 展示资料。"""
    return await get("chat_identity").profiles_by_tinode_uids(db, tinode_uids)


async def profiles_by_user_ids(
    db: AsyncSession, user_ids: list[uuid.UUID]
) -> list[dict[str, Any]]:
    """按 LKM 账号 id 批量取展示资料。"""
    return await get("chat_identity").profiles_by_user_ids(db, user_ids)


async def resolve_uids(
    db: AsyncSession, user_ids: list[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """批量账号 id → 裸 Tinode uid（没有映射的 id 不出现）。"""
    return await get("chat_identity").resolve_uids(db, user_ids)


async def get_active_ban(db: AsyncSession, user_id: uuid.UUID) -> Any | None:
    """当前生效的聊天封禁（无/已到期为 None）。"""
    return await get("chat_identity").get_active_ban(db, user_id)


async def set_ban(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    until: datetime.datetime | None,
    reason: str,
    created_by: uuid.UUID | None,
) -> Any:
    """写入/覆盖聊天封禁（``until is None`` = 永久）。"""
    return await get("chat_identity").set_ban(
        db, user_id, until=until, reason=reason, created_by=created_by
    )


async def clear_ban(db: AsyncSession, user_id: uuid.UUID) -> bool:
    """解除聊天封禁；返回是否删掉了一行。"""
    return await get("chat_identity").clear_ban(db, user_id)


async def list_bans(
    db: AsyncSession, *, offset: int = 0, limit: int = 50
) -> tuple[list[dict[str, Any]], int]:
    """后台封禁列表（含已到期行）。"""
    return await get("chat_identity").list_bans(db, offset=offset, limit=limit)
