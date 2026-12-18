"""Send worker keeps delivery credentials in AUTH and propagates failures."""

import pytest

from app.modules.accounts import tasks
from app.ports_http import auth_http


async def test_send_bridge_contract(monkeypatch):
    sent = []

    async def post(path, *, label, json):
        sent.append((path, json))
        return {"ok": True}

    monkeypatch.setattr(auth_http, "post", post)
    await tasks.send_code("phone", "+8613800000000", "123456")
    await tasks.send_magic_link("user@example.test", "https://example.test/login")
    assert sent == [
        (
            "/auth/internal/messages/code",
            {"channel": "phone", "contact": "+8613800000000", "code": "123456"},
        ),
        (
            "/auth/internal/messages/magic-link",
            {"email": "user@example.test", "link": "https://example.test/login"},
        ),
    ]


async def test_send_bridge_rejection_retries(monkeypatch):
    async def post(*args, **kwargs):
        return {"__status__": 401, "__body__": {}}

    monkeypatch.setattr(auth_http, "post", post)
    with pytest.raises(RuntimeError, match="rejected"):
        await tasks.send_code("email", "user@example.test", "123456")
