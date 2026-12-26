"""Provider dispatch owns device tokens; chat sees opaque device references only."""

import asyncio
import uuid
from collections.abc import Sequence
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.notification.apns import send_apns
from app.modules.notification.fcm import send_fcm
from app.modules.notification.huawei import send_notification
from app.modules.notification.models import NotificationToken
from app.ports.notification import PushDevice

#: Platforms that share one provider entry point.
FCM_PLATFORMS = frozenset({"fcm", "web", "android"})
APNS_PLATFORMS = frozenset({"apns", "ios"})
HUAWEI_PLATFORMS = frozenset({"huawei"})

#: Body Huawei Push gets; the chat payload is routing metadata only.
HUAWEI_BODY = {"title": "理科迷", "body": "您有一条新消息"}


async def list_push_devices(db: AsyncSession, user_id: uuid.UUID) -> list[PushDevice]:
    rows = (
        await db.execute(
            select(NotificationToken.id, NotificationToken.device_id).where(
                NotificationToken.user_id == user_id
            )
        )
    ).all()
    return [PushDevice(id=row.id, device_id=row.device_id) for row in rows]


async def list_push_devices_for_users(
    db: AsyncSession, user_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[PushDevice]]:
    """多个用户的设备表（一次查询）；无设备的用户不出现在结果里。

    大群离线推送按成员逐个查设备会退化成 N 次往返，这里一次取回后按用户分组。
    """
    ids = list(dict.fromkeys(user_ids))
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(
                NotificationToken.user_id,
                NotificationToken.id,
                NotificationToken.device_id,
            ).where(NotificationToken.user_id.in_(ids))
        )
    ).all()
    grouped: dict[uuid.UUID, list[PushDevice]] = {}
    for row in rows:
        grouped.setdefault(row.user_id, []).append(
            PushDevice(id=row.id, device_id=row.device_id)
        )
    return grouped


async def send_chat_push_many(
    db: AsyncSession,
    devices: Sequence[tuple[uuid.UUID, uuid.UUID]],
    payload: dict[str, Any],
) -> set[uuid.UUID]:
    """Push one identical payload to many devices; returns the device ids dispatched.

    ``devices`` is ``(user_id, device_id)`` pairs. A large room would otherwise
    pay a token query, a provider client and a credential read per device; here
    the tokens are fetched once, grouped by platform, and each provider is
    entered once with its whole token list.

    A device whose token row no longer belongs to the expected user is skipped,
    as is one on an unknown platform. Tokens the provider reports as permanently
    dead are dropped. An unexpected provider failure still raises, exactly as
    the single-device path did — the caller rolls back and the message is retried.
    """
    owners = {device_id: user_id for user_id, device_id in devices}
    if not owners:
        return set()
    # order_by keeps row lock acquisition deterministic, so two workers holding
    # overlapping device sets cannot deadlock on the token rows.
    rows = (
        await db.scalars(
            select(NotificationToken)
            .where(NotificationToken.id.in_(list(owners)))
            .order_by(NotificationToken.id)
            .with_for_update()
        )
    ).all()
    buckets: dict[str, list[NotificationToken]] = {"fcm": [], "apns": [], "huawei": []}
    for row in rows:
        if owners.get(row.id) != row.user_id:
            continue
        for name, platforms in (
            ("fcm", FCM_PLATFORMS),
            ("apns", APNS_PLATFORMS),
            ("huawei", HUAWEI_PLATFORMS),
        ):
            if row.platform in platforms:
                buckets[name].append(row)
                break

    async def to_fcm() -> list[str]:
        return await send_fcm([row.token for row in buckets["fcm"]], payload)

    async def to_apns() -> list[str]:
        return await send_apns([row.token for row in buckets["apns"]], payload)

    async def to_huawei() -> list[str]:
        if not buckets["huawei"]:
            return []
        # Huawei takes up to 1000 tokens per request, so it needs no per-token
        # concurrency; one client for the whole fan-out is the win here.
        async with httpx.AsyncClient(timeout=10) as client:
            await send_notification(
                client, [row.token for row in buckets["huawei"]], HUAWEI_BODY
            )
        return []

    # Providers are independent, so a slow APNs round trip should not hold up
    # FCM. return_exceptions: let all three settle, then report the first failure.
    outcomes = await asyncio.gather(
        to_fcm(), to_apns(), to_huawei(), return_exceptions=True
    )
    invalid: set[str] = set()
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            raise outcome
        invalid.update(outcome)

    dispatched = {row.id for rows_ in buckets.values() for row in rows_}
    if invalid:
        dead = [
            row.id
            for rows_ in buckets.values()
            for row in rows_
            if row.token in invalid
        ]
        # Delete by primary key: the same token string may be bound to another
        # user, and only this device's row is known to be dead.
        await db.execute(
            delete(NotificationToken).where(NotificationToken.id.in_(dead))
        )
    return dispatched
