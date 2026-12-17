"""扇出路径的批量化：Centrifugo batch/broadcast 与 presence 批量查询。

大群里逐成员一次 HTTP 会把单条消息的扇出成本线性放大，故这里锁住「一次请求
覆盖多个频道/成员」的行为，以及分块边界。
"""

from __future__ import annotations

import pytest

from app.modules.chat import presence, realtime


class _Response:
    def __init__(self, payload: dict) -> None:
        self.status_code = 200
        self._payload = payload

    def json(self) -> dict:
        return self._payload


class _Client:
    """记录每次 POST 的假 httpx client。"""

    calls: list[tuple[str, dict]] = []

    def __init__(self, **kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def post(self, url, **kwargs):
        _Client.calls.append((url, kwargs))
        body = kwargs["json"]
        if url.endswith("/api/batch"):
            # 真实 reply 形如 {"presence": {"presence": {...}}}：比单命令多一层。
            return _Response(
                {
                    "replies": [
                        {"presence": {"presence": {}}} for _ in body["commands"]
                    ]
                }
            )
        return _Response({"result": {}})


@pytest.fixture(autouse=True)
def _fake_client(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import settings

    _Client.calls = []
    monkeypatch.setattr(settings, "centrifugo_api_key", "private-key")
    monkeypatch.setattr(settings, "centrifugo_url", "http://realtime:8000")
    monkeypatch.setattr(realtime.httpx, "AsyncClient", _Client)


async def test_broadcast_sends_all_channels_in_one_request() -> None:
    await realtime.broadcast(
        [f"user:{i}" for i in range(50)], {"event": "room_changed", "room_id": "grp"}
    )
    assert len(_Client.calls) == 1
    url, request = _Client.calls[0]
    assert url == "http://realtime:8000/api/broadcast"
    assert len(request["json"]["channels"]) == 50
    assert request["json"]["data"]["room_id"] == "grp"
    # 密钥只在请求头，不进 body。
    assert "private-key" not in str(request["json"])


async def test_broadcast_chunks_large_channel_lists() -> None:
    channels = [f"user:{i}" for i in range(realtime.BROADCAST_CHUNK + 10)]
    await realtime.broadcast(channels, {"event": "room_changed"})
    assert len(_Client.calls) == 2
    assert len(_Client.calls[0][1]["json"]["channels"]) == realtime.BROADCAST_CHUNK
    assert len(_Client.calls[1][1]["json"]["channels"]) == 10


async def test_online_users_batches_presence_lookups() -> None:
    assert await presence.online_users(["a", "b", "c"]) == set()
    assert len(_Client.calls) == 1
    url, request = _Client.calls[0]
    assert url == "http://realtime:8000/api/batch"
    assert [cmd["presence"]["channel"] for cmd in request["json"]["commands"]] == [
        "user:a",
        "user:b",
        "user:c",
    ]
    assert request["json"]["parallel"] is True


async def test_online_users_dedupes_and_tolerates_failed_replies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_batch(commands, *, parallel: bool = True):
        assert parallel is True
        return [
            {"presence": {"presence": {"c1": {"user": "a"}}}},
            # 单个 reply 带 error 时，该成员按离线处理，不影响其余成员。
            {"error": {"code": 108, "message": "not available"}},
        ]
    monkeypatch.setattr(presence, "batch", fake_batch)
    assert await presence.online_users(["a", "b", "a"]) == {"a"}


async def test_batch_chunks_large_command_lists() -> None:
    commands = [
        {"presence": {"channel": f"user:u{i}"}}
        for i in range(realtime.BATCH_CHUNK + 5)
    ]
    replies = await realtime.batch(commands)
    assert len(replies) == len(commands)
    assert len(_Client.calls) == 2
    assert len(_Client.calls[0][1]["json"]["commands"]) == realtime.BATCH_CHUNK
    assert len(_Client.calls[1][1]["json"]["commands"]) == 5
