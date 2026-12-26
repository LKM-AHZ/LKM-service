"""Reliable transport and offline push subscriptions on existing worker processes."""

import json

from sqlalchemy import select

from app.bus.topics import RKEY_CLEANUP, SUB_CHAT, SUB_CHAT_PUSH, SUB_JOBS
from app.db.session import new_worker_session
from app.modules.chat.models import ChatMember, ChatMessage
from app.modules.chat.realtime import broadcast, ensure_unsubscribed, publish
from app.task_registry import register_cron_job, register_task
from app.worker import register_worker_subscription


async def publish_chat_realtime(room_id: str, event: str, payload_json: str) -> None:
    payload = json.loads(payload_json)
    if event == "revoke":
        await ensure_unsubscribed(room_id, payload["user_id"])
        return
    db = await new_worker_session()
    try:
        if event == "message":
            row = await db.get(ChatMessage, payload["message_id"])
            if row is None:
                raise RuntimeError("Outbox references missing chat message")
            from app.modules.chat.indexing import index_message

            await index_message(db, row)
            await db.commit()
            payload = {
                "message_id": row.id,
                "seq": row.seq,
                "event_id": f"message:{row.id}",
            }
        recipients = list(
            (
                await db.scalars(
                    select(ChatMember.user_id).where(
                        ChatMember.room_id == room_id,
                        ChatMember.left_at.is_(None),
                    )
                )
            ).all()
        )
    finally:
        await db.close()
    await publish(room_id, event, {"room_id": room_id, **payload})
    # Room discovery and multi-device refresh; bodies go only to room members.
    # One broadcast call per chunk instead of one HTTP round trip per member.
    # Only room-level events use ``room_changed``: clients reopen/invalidate the
    # room state on it, and sending that for every message or read receipt
    # bounced an open room through its loading branch in a refresh loop.
    await broadcast(
        [f"user:{user_id}" for user_id in recipients],
        {
            "event": "room_changed" if event in {"room", "member"} else "chat_wakeup",
            "room_id": room_id,
        },
    )


async def push_chat_message(message_id: str) -> None:
    from app.modules.chat.chat_push import deliver_chat_push

    await deliver_chat_push(message_id)


async def cleanup_expired_placeholders() -> None:
    """墓碑化超过 TTL 仍未 finalize 的上传占位行。"""
    from app.modules.chat import message_service

    db = await new_worker_session()
    try:
        await message_service.expire_stale_placeholders(db)
        await db.commit()
    finally:
        await db.close()


register_task(SUB_CHAT.name, "publish_chat_realtime", publish_chat_realtime)
register_task(SUB_CHAT_PUSH.name, "push_chat_message", push_chat_message)
register_worker_subscription("content-index", SUB_CHAT.name)
register_worker_subscription("notification", SUB_CHAT_PUSH.name)

register_task(
    SUB_JOBS.name, "cleanup_expired_placeholders", cleanup_expired_placeholders
)
register_cron_job(
    job_id="cleanup_expired_placeholders",
    cron="*/15 * * * *",
    routing_key=RKEY_CLEANUP,
    fn="cleanup_expired_placeholders",
)
