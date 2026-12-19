"""Send worker forwards auth messages over the internal HTTP boundary."""

from app.bus.topics import (
    RKEY_CLEANUP,
    SUB_JOBS,
    SUB_SEND,
)
from app.ports_http import auth_http
from app.task_registry import register_cron_job, register_task


async def send_code(channel_key: str, contact: str, code: str) -> None:
    result = await auth_http.post(
        "/auth/internal/messages/code",
        label="messages.code",
        json={"channel": channel_key, "contact": contact, "code": code},
    )
    if not auth_http.is_ok(result):
        raise RuntimeError("AUTH rejected code delivery")


async def send_magic_link(email: str, link: str) -> None:
    result = await auth_http.post(
        "/auth/internal/messages/magic-link",
        label="messages.magic_link",
        json={"email": email, "link": link},
    )
    if not auth_http.is_ok(result):
        raise RuntimeError("AUTH rejected magic link delivery")


register_task(SUB_SEND.name, "send_code", send_code)
register_task(SUB_SEND.name, "send_magic_link", send_magic_link)


async def cleanup_account_presence() -> None:
    """移除一天前过期的设备租约；短暂离线保留最后活跃时刻供重连使用。"""
    import datetime

    from sqlalchemy import delete

    from app.db.base import now_iso
    from app.db.session import new_worker_session
    from app.modules.accounts.models import AccountPresence

    db = await new_worker_session()
    try:
        await db.execute(
            delete(AccountPresence).where(
                AccountPresence.expires_at < now_iso() - datetime.timedelta(days=1)
            )
        )
        await db.commit()
    finally:
        await db.close()


register_task(SUB_JOBS.name, "cleanup_account_presence", cleanup_account_presence)
register_cron_job(
    job_id="cleanup_account_presence",
    cron="15 * * * *",
    routing_key=RKEY_CLEANUP,
    fn="cleanup_account_presence",
)
