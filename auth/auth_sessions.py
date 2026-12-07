"""登录会话实现（auth 库权威）：refresh_tokens 的读、分组与撤销。

业务侧经 ``core.ports.auth_sessions`` 调用；本文件只在 auth 进程/同进程装配内
被 ``auth.ports_impl`` 引用。

一条 ``refresh_tokens`` 行 = 一个会话；同一 ``device_id`` 的多条会话聚合成一台设备
（桌面 `SnAuthDeviceWithSession`）。刷新轮换会新建行并拷贝设备字段，所以设备和
自定义名称跨轮换稳定。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from auth.models import RefreshToken
from core.config import settings

#: 最近一次使用距今多近算「在线」。桌面每 5 分钟刷新一次令牌，默认 10 分钟留出抖动余量。
_ONLINE_WINDOW = datetime.timedelta(minutes=settings.online_window_minutes)


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _last_used(row: RefreshToken) -> datetime.datetime:
    return row.last_used_at or row.created_at


def _is_online(row: RefreshToken, now: datetime.datetime) -> bool:
    if row.revoked_at is not None:
        return False
    return now - _last_used(row) <= _ONLINE_WINDOW


def _session_dict(
    row: RefreshToken,
    *,
    now: datetime.datetime,
    current_hash: str | None,
    children_count: int,
) -> dict[str, Any]:
    """refresh_tokens 行 → 路由可直接映射的会话字段（不暴露 token_hash）。"""
    return {
        "id": str(row.id),
        "kind": row.kind,
        "client_id": row.client_id,
        "scopes": list(row.scopes or []),
        "active_roles": list(row.active_roles or []),
        "device_id": row.device_id,
        "device_name": row.device_name,
        "platform": int(row.platform or 0),
        "ip_address": row.ip_address,
        "user_agent": row.user_agent,
        "location": row.location,
        "label": row.label,
        "trusted": bool(row.trusted),
        "parent_id": str(row.parent_id) if row.parent_id is not None else None,
        "created_at": row.created_at,
        "last_used_at": row.last_used_at,
        "expires_at": row.expires_at,
        "revoked_at": row.revoked_at,
        "is_current": bool(
            current_hash is not None and row.token_hash == current_hash
        ),
        "is_online": _is_online(row, now),
        "children_count": children_count,
        "category": "browser" if int(row.platform or 0) == 1 else "device",
    }


def _apply_type(stmt: Any, type_: int | None) -> Any:
    if type_ == 0:  # 登录会话（没有客户端绑定）
        return stmt.where(
            RefreshToken.client_id.is_(None), RefreshToken.kind != "api"
        )
    if type_ == 1:  # OAuth 授权码会话
        return stmt.where(RefreshToken.client_id.is_not(None))
    if type_ == 2:  # OIDC（当前无独立 kind，保留过滤语义）
        return stmt.where(RefreshToken.kind == "oidc")
    if type_ == 3:  # API key 会话
        return stmt.where(RefreshToken.kind == "api")
    return stmt


def _base_query(user_id: uuid.UUID) -> Any:
    return select(RefreshToken).where(
        RefreshToken.user_id == user_id,
        RefreshToken.revoked_at.is_(None),
    )


async def _count(db: AsyncSession, stmt: Any) -> int:
    subquery = stmt.order_by(None).subquery()
    total = await db.scalar(select(func.count()).select_from(subquery))
    return int(total or 0)


async def _child_counts(
    db: AsyncSession, user_id: uuid.UUID, parent_ids: list[uuid.UUID]
) -> dict[uuid.UUID, int]:
    if not parent_ids:
        return {}
    rows = await db.execute(
        select(RefreshToken.parent_id, func.count())
        .where(
            RefreshToken.user_id == user_id,
            RefreshToken.revoked_at.is_(None),
            RefreshToken.parent_id.in_(parent_ids),
        )
        .group_by(RefreshToken.parent_id)
    )
    return {parent_id: int(count) for parent_id, count in rows.all() if parent_id}


async def _page(
    db: AsyncSession,
    stmt: Any,
    *,
    user_id: uuid.UUID,
    offset: int,
    limit: int,
    current_hash: str | None,
) -> tuple[list[dict[str, Any]], int]:
    total = await _count(db, stmt)
    rows = (
        await db.scalars(
            stmt.order_by(
                func.coalesce(
                    RefreshToken.last_used_at, RefreshToken.created_at
                ).desc(),
                RefreshToken.created_at.desc(),
            )
            .offset(offset)
            .limit(limit)
        )
    ).all()
    counts = await _child_counts(db, user_id, [row.id for row in rows])
    now = _now()
    return [
        _session_dict(
            row,
            now=now,
            current_hash=current_hash,
            children_count=counts.get(row.id, 0),
        )
        for row in rows
    ], total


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
    stmt = _base_query(user_id)
    # 树浏览（无过滤）只看根会话；一旦按类型/客户端搜索，层级不再挡住结果。
    if not include_children and type is None and client_id is None:
        stmt = stmt.where(RefreshToken.parent_id.is_(None))
    stmt = _apply_type(stmt, type)
    if client_id is not None:
        stmt = stmt.where(RefreshToken.client_id == client_id)
    return await _page(
        db,
        stmt,
        user_id=user_id,
        offset=offset,
        limit=limit,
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
    try:
        parsed = uuid.UUID(parent_id)
    except ValueError:
        return [], 0
    stmt = _base_query(user_id).where(RefreshToken.parent_id == parsed)
    return await _page(
        db,
        stmt,
        user_id=user_id,
        offset=offset,
        limit=limit,
        current_hash=current_hash,
    )


def _device_key(row: RefreshToken) -> str:
    return row.device_id or str(row.id)


def _device_dict(
    key: str, rows: list[RefreshToken], *, now: datetime.datetime,
    current_hash: str | None,
) -> dict[str, Any]:
    latest = rows[0]
    counts = {row.id: 0 for row in rows}
    sessions = [
        _session_dict(
            row,
            now=now,
            current_hash=current_hash,
            children_count=counts[row.id],
        )
        for row in rows
    ]
    label = next((row.label for row in rows if row.label), None)
    name = next((row.device_name for row in rows if row.device_name), latest.kind)
    platform = next((int(row.platform or 0) for row in rows if row.platform), 0)
    return {
        "id": key,
        "device_id": latest.device_id or str(latest.id),
        "device_name": name,
        "device_label": label,
        "platform": platform,
        "sessions": sessions,
        "is_current": any(session["is_current"] for session in sessions),
        "category": "browser" if platform == 1 else "device",
        "trusted": any(bool(row.trusted) for row in rows),
        "is_online": any(session["is_online"] for session in sessions),
        "created_at": latest.created_at,
        "updated_at": _last_used(latest),
    }


async def list_devices(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    offset: int = 0,
    limit: int = 50,
    current_hash: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    rows = (
        await db.scalars(
            # 设备是物理客户端：第三方 OAuth 子会话挂在某个登录会话下，不算设备。
            _base_query(user_id)
            .where(RefreshToken.parent_id.is_(None))
            .order_by(
                func.coalesce(
                    RefreshToken.last_used_at, RefreshToken.created_at
                ).desc()
            )
        )
    ).all()
    grouped: dict[str, list[RefreshToken]] = {}
    for row in rows:
        grouped.setdefault(_device_key(row), []).append(row)
    keys = sorted(
        grouped,
        key=lambda key: _last_used(grouped[key][0]),
        reverse=True,
    )
    now = _now()
    return [
        _device_dict(key, grouped[key], now=now, current_hash=current_hash)
        for key in keys[offset : offset + limit]
    ], len(keys)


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
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    keep_hash: str | None = None,
) -> int:
    stmt = update(RefreshToken).where(
        RefreshToken.user_id == user_id,
        RefreshToken.revoked_at.is_(None),
    )
    if keep_hash:
        stmt = stmt.where(RefreshToken.token_hash != keep_hash)
    result = await db.execute(stmt.values(revoked_at=_now()))
    await db.flush()
    return int(getattr(result, "rowcount", 0) or 0)


def _parse_uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _device_conditions(device_id: str) -> list[Any]:
    conditions = [RefreshToken.device_id == device_id]
    parsed = _parse_uuid(device_id)
    if parsed is not None:
        # 旧会话没有 device_id，桌面展示的 device_id 回落到 token id。
        conditions.append(
            and_(RefreshToken.device_id.is_(None), RefreshToken.id == parsed)
        )
    return conditions


async def _revoke_device_rows(
    db: AsyncSession,
    user_id: uuid.UUID,
    device_id: str,
) -> int:
    result = await db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.user_id == user_id,
            RefreshToken.revoked_at.is_(None),
            or_(*_device_conditions(device_id)),
        )
        .values(revoked_at=_now())
    )
    await db.flush()
    return int(getattr(result, "rowcount", 0) or 0)


async def revoke_device(
    db: AsyncSession, user_id: uuid.UUID, device_id: str
) -> int:
    return await _revoke_device_rows(db, user_id, device_id)


async def _keep_device_id(
    db: AsyncSession, user_id: uuid.UUID, keep_hash: str | None
) -> str | None:
    """当前 token 的 ``device_id``；用于「撤销其他设备」时保留本机。"""
    if not keep_hash:
        return None
    return await db.scalar(
        select(RefreshToken.device_id).where(
            RefreshToken.user_id == user_id,
            RefreshToken.token_hash == keep_hash,
        )
    )


async def revoke_other_devices(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    keep_hash: str | None = None,
) -> int:
    keep_device = await _keep_device_id(db, user_id, keep_hash)
    stmt = update(RefreshToken).where(
        RefreshToken.user_id == user_id,
        RefreshToken.revoked_at.is_(None),
    )
    if keep_device is not None:
        # 新设备：按 device_id 保留整台设备（包含它的历史会话）。
        stmt = stmt.where(RefreshToken.device_id.is_distinct_from(keep_device))
    elif keep_hash:
        # 旧会话没有 device_id：只能按当前 token 精确保留。
        stmt = stmt.where(RefreshToken.token_hash != keep_hash)
    result = await db.execute(stmt.values(revoked_at=_now()))
    await db.flush()
    return int(getattr(result, "rowcount", 0) or 0)


async def rename_device(
    db: AsyncSession,
    user_id: uuid.UUID,
    device_id: str,
    label: str,
) -> bool:
    result = await db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.user_id == user_id,
            or_(*_device_conditions(device_id)),
        )
        .values(label=label.strip())
    )
    await db.flush()
    return bool(getattr(result, "rowcount", 0))
