"""聊天身份读缝：LKM 账号 ↔ Tinode uid、按 uid 取展示资料、用户搜索、聊天封禁。

聊天账号的真身在 Tinode，LKM 只持有 ``tinode_links`` 的单向映射。业务侧（``chat``
模块）不能直接 import auth，全部经 ``core.ports.chat_identity`` 转发到本文件。

封禁独立成 ``chat_bans`` 表而不是给 ``users`` 加列：生产默认走 ``create_all`` 加性建表，
它只建缺失的表、不会给既有表补列。Tinode 侧已建立的会话要到 token 过期（当前 14 天）
才断开，这是不接 Tinode root API 时的已知边界。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.models import ChatBan, Profile, TinodeLink, User
from core.db.base import now_iso

SEARCH_LIMIT_MAX = 50


def bare_uid(raw: str) -> str:
    """``usrAbC`` → ``AbC``（映射表存的是桥回调给的裸 uid）。"""
    value = raw.strip()
    return value[3:] if value.startswith("usr") else value


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _user_row(row: Any) -> dict[str, Any]:
    return {
        "user_id": row.id,
        "username": row.username,
        "nickname": row.nickname,
        "avatar": row.avatar,
        "role": row.role,
        "account_level": row.account_level,
        # 统一成裸 uid：桥按 Tinode 回调原样存，历史上两种形态都可能出现。
        "tinode_uid": bare_uid(row.tinode_uid) if row.tinode_uid else None,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


_USER_SELECT = (
    select(
        User.id,
        User.username,
        User.account_level,
        User.created_at,
        User.updated_at,
        Profile.nickname,
        Profile.avatar,
        Profile.role,
        TinodeLink.tinode_uid,
    )
    .outerjoin(Profile, Profile.user_id == User.id)
    .outerjoin(TinodeLink, TinodeLink.user_id == User.id)
)


async def search_users(
    db: AsyncSession, query: str | None, *, limit: int = 20
) -> list[dict[str, Any]]:
    """按用户名/昵称搜活跃账号；没有 Tinode 映射的也返回（uid 为 None）。"""
    limit = max(1, min(limit, SEARCH_LIMIT_MAX))
    stmt = _USER_SELECT.where(
        User.is_locked.is_(False), User.admission_status == "active"
    )
    if query:
        pattern = f"%{_escape_like(query.strip())}%"
        stmt = stmt.where(
            or_(
                User.username.ilike(pattern, escape="\\"),
                Profile.nickname.ilike(pattern, escape="\\"),
            )
        )
    rows = (await db.execute(stmt.order_by(User.username).limit(limit))).all()
    return [_user_row(row) for row in rows]


async def profiles_by_tinode_uids(
    db: AsyncSession, tinode_uids: list[str]
) -> list[dict[str, Any]]:
    """按 Tinode uid（带不带 ``usr`` 都可以）批量取 LKM 展示资料。"""
    uids = {bare_uid(uid) for uid in tinode_uids if uid and uid.strip()}
    if not uids:
        return []
    rows = (
        await db.execute(_USER_SELECT.where(TinodeLink.tinode_uid.in_(uids)))
    ).all()
    return [_user_row(row) for row in rows]


async def profiles_by_user_ids(
    db: AsyncSession, user_ids: list[uuid.UUID]
) -> list[dict[str, Any]]:
    """按 LKM 账号 id 批量取展示资料（邀请人/举报人名称用）。"""
    ids = {user_id for user_id in user_ids if user_id}
    if not ids:
        return []
    rows = (await db.execute(_USER_SELECT.where(User.id.in_(ids)))).all()
    return [_user_row(row) for row in rows]


async def resolve_uids(
    db: AsyncSession, user_ids: list[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """批量账号 id → 裸 Tinode uid；没有映射的 id 不出现在结果里。"""
    ids = {user_id for user_id in user_ids if user_id}
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(TinodeLink.user_id, TinodeLink.tinode_uid).where(
                TinodeLink.user_id.in_(ids)
            )
        )
    ).all()
    return {row.user_id: bare_uid(row.tinode_uid) for row in rows}


async def get_active_ban(db: AsyncSession, user_id: uuid.UUID) -> ChatBan | None:
    """当前生效的聊天封禁；已到期/不存在的返回 None。"""
    ban = await db.get(ChatBan, user_id)
    if ban is None:
        return None
    if ban.banned_until is not None and ban.banned_until <= now_iso():
        return None
    return ban


async def set_ban(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    until: datetime.datetime | None,
    reason: str,
    created_by: uuid.UUID | None,
) -> ChatBan:
    """写入/覆盖一条聊天封禁（``until is None`` = 永久）。"""
    ban = await db.get(ChatBan, user_id)
    if ban is None:
        ban = ChatBan(
            user_id=user_id,
            banned_until=until,
            reason=reason,
            created_by=created_by,
        )
        db.add(ban)
    else:
        ban.banned_until = until
        ban.reason = reason
        ban.created_by = created_by
    await db.flush()
    return ban


async def clear_ban(db: AsyncSession, user_id: uuid.UUID) -> bool:
    ban = await db.get(ChatBan, user_id)
    if ban is None:
        return False
    await db.delete(ban)
    await db.flush()
    return True


async def list_bans(
    db: AsyncSession, *, offset: int = 0, limit: int = 50
) -> tuple[list[dict[str, Any]], int]:
    """后台封禁列表（含已到期行，便于审计/解封）。"""
    total = int(
        await db.scalar(select(func.count()).select_from(ChatBan)) or 0
    )
    rows = (
        await db.execute(
            select(
                ChatBan.user_id,
                ChatBan.banned_until,
                ChatBan.reason,
                ChatBan.created_by,
                ChatBan.created_at,
                User.username,
                Profile.nickname,
            )
            .join(User, User.id == ChatBan.user_id)
            .outerjoin(Profile, Profile.user_id == ChatBan.user_id)
            .order_by(ChatBan.created_at.desc())
            .offset(max(offset, 0))
            .limit(max(1, min(limit, 100)))
        )
    ).all()
    return (
        [
            {
                "user_id": row.user_id,
                "username": row.username,
                "nickname": row.nickname,
                "banned_until": row.banned_until,
                "reason": row.reason,
                "created_by": row.created_by,
                "created_at": row.created_at,
                "active": row.banned_until is None
                or row.banned_until > now_iso(),
            }
            for row in rows
        ],
        total,
    )
