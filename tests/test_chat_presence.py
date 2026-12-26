import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.config import settings
from app.modules.chat import presence
from app.modules.chat.router_messages import webhook


async def test_online_users_uses_authoritative_per_user_presence(monkeypatch):
    async def batch(commands, *, parallel: bool = True):
        assert parallel is True
        return [
            {"presence": {"presence": {"device": {"user": "a"}}}}
            if cmd["presence"]["channel"] == "user:a"
            else {"presence": {"presence": {}}}
            for cmd in commands
        ]

    monkeypatch.setattr(presence, "batch", batch)
    assert await presence.online_users(["a", "b", "a"]) == {"a"}


async def test_forged_webhook_is_rejected_before_body_is_read(monkeypatch):
    monkeypatch.setattr(settings, "centrifugo_webhook_secret", "expected")
    request = Request(
        {"type": "http", "headers": [(b"x-chat-webhook-secret", b"forged")]}
    )
    with pytest.raises(HTTPException) as error:
        await webhook(request)
    assert error.value.status_code == 401
