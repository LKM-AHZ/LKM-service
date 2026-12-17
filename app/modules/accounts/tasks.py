"""Send worker forwards auth messages over the internal HTTP boundary."""

from app.messaging import SUB_SEND
from app.ports_http import auth_http
from app.task_registry import register_task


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
