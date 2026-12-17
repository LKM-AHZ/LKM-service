import pytest

from app.config import settings
from app.modules.chat import realtime


async def test_publish_uses_private_api_key_and_stable_idempotency(monkeypatch):
    calls = []

    class Response:
        status_code = 200

        def json(self):
            return {"result": {}}

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return Response()

    monkeypatch.setattr(settings, "centrifugo_api_key", "private-key")
    monkeypatch.setattr(settings, "centrifugo_url", "http://realtime:8000")
    monkeypatch.setattr(realtime.httpx, "AsyncClient", Client)
    await realtime.publish("grp", "message", {"message_id": "m", "event_id": "m:1"})
    url, request = calls[0]
    assert url == "http://realtime:8000/api/publish"
    assert request["headers"] == {"X-API-Key": "private-key"}
    assert request["json"]["idempotency_key"] == "m:1"
    assert request["json"]["channel"] == "room:grp"
    assert "private-key" not in str(request["json"])
    Response.status_code = 503
    with pytest.raises(RuntimeError):
        await realtime.publish("grp", "message", {"message_id": "m"})
