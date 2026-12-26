import json
from types import SimpleNamespace

import pytest

from app.config import settings
from app.modules.chat import indexing, realtime, tasks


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


@pytest.mark.parametrize(
    ("event", "payload", "expected"),
    [
        ("room", {"action": "updated"}, "room_changed"),
        ("member", {"action": "joined", "account_id": "u"}, "room_changed"),
        ("message", {"message_id": "m1"}, "chat_wakeup"),
        ("read", {"account_id": "u", "seq": 1}, "chat_wakeup"),
    ],
)
async def test_personal_wakeup_only_marks_room_level_changes(
    monkeypatch: pytest.MonkeyPatch, event: str, payload: dict, expected: str
) -> None:
    class _Rows:
        def all(self) -> list[str]:
            return ["acct-1"]

    class _Session:
        async def get(self, *args):
            return SimpleNamespace(id="m1", seq=1)

        async def scalars(self, stmt):
            return _Rows()

        async def commit(self) -> None:
            pass

        async def close(self) -> None:
            pass

    async def _new_session():
        return _Session()

    async def _index(db, row) -> None:
        pass

    published: list[tuple] = []
    broadcasted: list[tuple] = []

    async def _publish(room_id, name, data) -> None:
        published.append((room_id, name, data))

    async def _broadcast(channels, data) -> None:
        broadcasted.append((channels, data))

    monkeypatch.setattr(tasks, "new_worker_session", _new_session)
    monkeypatch.setattr(tasks, "publish", _publish)
    monkeypatch.setattr(tasks, "broadcast", _broadcast)
    monkeypatch.setattr(indexing, "index_message", _index)

    await tasks.publish_chat_realtime("grp", event, json.dumps(payload))

    assert published[0][1] == event
    assert broadcasted[0][0] == ["user:acct-1"]
    assert broadcasted[0][1]["event"] == expected
    assert broadcasted[0][1]["room_id"] == "grp"
