"""Provider dispatch owns device tokens; chat sees opaque device references only."""

import uuid
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.notification.apns import send_apns
from app.modules.notification.fcm import send_fcm
from app.modules.notification.huawei import send_notification
from app.modules.notification.models import NotificationToken
from app.ports.notification import PushDevice


async def list_push_devices(db: AsyncSession, user_id: uuid.UUID) -> list[PushDevice]:
    rows = (await db.execute(select(NotificationToken.id, NotificationToken.device_id)
        .where(NotificationToken.user_id == user_id))).all()
    return [PushDevice(id=row.id, device_id=row.device_id) for row in rows]


async def send_chat_push(
    db: AsyncSession, user_id: uuid.UUID, device_id: uuid.UUID, payload: dict[str, Any],
) -> bool:
    device = await db.scalar(select(NotificationToken).where(
        NotificationToken.id == device_id, NotificationToken.user_id == user_id
    ).with_for_update())
    if device is None:
        return False
    if device.platform in {"fcm", "web", "android"}:
        invalid = await send_fcm([device.token], payload)
    elif device.platform in {"apns", "ios"}:
        invalid = await send_apns([device.token], payload)
    elif device.platform == "huawei":
        async with httpx.AsyncClient(timeout=10) as client:
            await send_notification(client, [device.token], {"title": "理科迷", "body": "您有一条新消息"})
        invalid = []
    else:
        return False
    if device.token in invalid:
        await db.delete(device)
    return True
