"""Cross-instance presence survives crashes, Redis loss and disconnect races."""

import asyncio
import uuid

import fakeredis.aioredis
import pytest

from app.ws import manager as ws_manager


class _WS:
    async def send_text(self, data: str) -> None:
        pass


@pytest.fixture
async def presence(monkeypatch):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    async def get_redis(key=None):
        return redis

    monkeypatch.setattr(ws_manager, "get_redis", get_redis)
    yield redis, uuid.uuid4(), [ws_manager.ConnectionManager() for _ in range(3)]
    await redis.aclose()


async def test_presence_is_shared_and_last_local_connection_releases(presence):
    redis, uid, (a, b, observer) = presence
    first, second, third = _WS(), _WS(), _WS()
    await a.register(uid, first)
    await a.register(uid, first)  # Duplicate registration must not leak a lease.
    await a.register(uid, second)
    await b.register(uid, third)
    assert await observer.are_online([uid]) == {uid}
    await a.unregister(uid, first)
    assert await redis.zcard(ws_manager._presence_key(uid)) == 2
    await a.unregister(uid, second)
    assert await observer.are_online([uid]) == {uid}
    await b.unregister(uid, third)
    await b.touch_presence(uid)  # An in-flight heartbeat cannot revive a closed user.
    assert await observer.are_online([uid]) == set()
    assert not await redis.exists(ws_manager._presence_key(uid))


async def test_other_instance_heartbeat_cannot_keep_crashed_lease_alive(presence):
    redis, uid, (a, b, observer) = presence
    await a.register(uid, _WS())
    live = _WS()
    await b.register(uid, live)
    key = ws_manager._presence_key(uid)
    # A has stopped heartbeating: put its deadline in the past without sleeping.
    await redis.zadd(key, {a._presence_token: 1})
    await b.touch_presence(uid)
    assert await redis.zcard(key) == 1
    await b.unregister(uid, live)
    assert await observer.are_online([uid]) == set()
    # Readers must ignore expired members even before another heartbeat prunes them.
    await redis.zadd(key, {a._presence_token: 1})
    assert await observer.are_online([uid]) == set()


async def test_redis_loss_rebuilds_each_instance_without_undercounting(presence):
    redis, uid, (a, b, observer) = presence
    first, second, third = _WS(), _WS(), _WS()
    await a.register(uid, first)
    await a.register(uid, second)
    await b.register(uid, third)
    await redis.delete(ws_manager._presence_key(uid))
    await asyncio.gather(a.touch_presence(uid), b.touch_presence(uid))
    await a.unregister(uid, first)
    await b.unregister(uid, third)
    assert await observer.are_online([uid]) == {uid}
    await a.unregister(uid, second)
    assert await observer.are_online([uid]) == set()


async def test_disconnect_waits_for_heartbeat_without_removing_other_owner(
    presence,
    monkeypatch,
):
    redis, uid, (a, b, observer) = presence
    first, second = _WS(), _WS()
    await a.register(uid, first)
    await b.register(uid, second)
    entered, resume = asyncio.Event(), asyncio.Event()
    original_time = redis.time

    async def paused_time():
        entered.set()
        await resume.wait()
        return await original_time()

    monkeypatch.setattr(redis, "time", paused_time)
    heartbeat = asyncio.create_task(a.touch_presence(uid))
    await asyncio.wait_for(entered.wait(), 1)
    disconnect = asyncio.create_task(a.unregister(uid, first))
    resume.set()
    await asyncio.gather(heartbeat, disconnect)
    assert await observer.are_online([uid]) == {uid}
    await b.unregister(uid, second)
    assert await observer.are_online([uid]) == set()
