"""
站内信写入口（端口）。

业务域通过此端口创建站内信，或将实时推送与站内信放入同一事务。
通知类型是落库值，也被偏好接口白名单使用，因此类型枚举由 notification 域维护。

业务域不直接写 ``notifications`` 表：聚合去重（同 actor+target 窗口内合并）、
偏好开关、负载结构都由 notification 域持有，跨域复制这些规则必然漂移。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ports.registry import get


def type_value(name: str) -> str:
    """把一个通知类型的**成员名**解析成落库值（如 ``"REVIEW_DIGEST"`` → ``"review_digest"``）。"""
    return get("notification_writer").type_value(name)


async def create(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    type: str,
    payload: dict[str, Any] | None = None,
    actor_id: uuid.UUID | None = None,
    target_id: uuid.UUID | None = None,
) -> Any:
    """落一条通知（不 commit，与调用方事务同生共死）。"""
    return await get("notification_writer").create(
        db,
        user_id=user_id,
        type=type,
        payload=payload,
        actor_id=actor_id,
        target_id=target_id,
    )


@dataclass(frozen=True)
class PushDevice:
    id: uuid.UUID
    device_id: str | None


async def list_push_devices(db: AsyncSession, user_id: uuid.UUID) -> list[PushDevice]:
    return await get("notification_writer").list_push_devices(db, user_id)


async def list_push_devices_for_users(
    db: AsyncSession, user_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[PushDevice]]:
    """多个用户的设备表（一次查询，按用户分组）。"""
    return await get("notification_writer").list_push_devices_for_users(db, user_ids)


async def send_chat_push_many(
    db: AsyncSession,
    devices: Sequence[tuple[uuid.UUID, uuid.UUID]],
    payload: dict[str, Any],
) -> set[uuid.UUID]:
    """Push one payload to many ``(user_id, device_id)`` pairs; returns dispatched ids.

    Grouped by platform so a large room does not pay a provider round trip and a
    credential read per device.
    """
    return await get("notification_writer").send_chat_push_many(db, devices, payload)


async def create_and_dispatch(db: AsyncSession, **kwargs: Any) -> Any:
    """站内信与实时投递 outbox 在调用方同一事务落库。"""
    return await get("notification_writer").create_and_dispatch(db, **kwargs)
