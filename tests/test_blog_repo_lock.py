"""跨副本的 blog 裸仓库写锁。"""

import asyncio
import threading

import pytest

import app.modules.blog.locks as locks
import app.redis as redis_mod
from app.err import BizError, CommonErr


class _FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.renewed = asyncio.Event()

    async def set(self, key, value, *, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True

    async def eval(self, script, numkeys, key, token, *args):
        if self.data.get(key) == token:
            if args:
                assert "expire" in script
                self.renewed.set()
                return 1
            del self.data[key]
            return 1
        return 0


async def test_repo_lock_serializes_writers(monkeypatch):
    redis = _FakeRedis()

    async def get_redis(_key=None):
        return redis

    monkeypatch.setattr(redis_mod, "get_redis", get_redis)
    order: list[str] = []

    async def writer(name: str) -> None:
        async with locks.repo_lock("demo"):
            order.append(f"{name}-start")
            await asyncio.sleep(0.05)
            order.append(f"{name}-end")

    await asyncio.gather(writer("a"), writer("b"))

    assert order in (
        ["a-start", "a-end", "b-start", "b-end"],
        ["b-start", "b-end", "a-start", "a-end"],
    )


@pytest.fixture
def redis(monkeypatch):
    client = _FakeRedis()

    async def get_redis(_key=None):
        return client

    monkeypatch.setattr(redis_mod, "get_redis", get_redis)
    return client


async def test_repo_lock_is_per_repository_and_times_out(redis):
    async with locks.repo_lock("first"), locks.repo_lock("second"):
        assert len(redis.data) == 2
        with pytest.raises(BizError) as exc:
            async with locks.repo_lock("first", wait_s=0):
                pytest.fail("second writer entered")
        assert exc.value.errcode == CommonErr.TIMEOUT
    assert redis.data == {}


async def test_renewal_stops_writer_if_ownership_changes(redis):
    with pytest.raises(BizError) as exc:
        async with locks.repo_lock("demo", ttl_s=1):
            await asyncio.wait_for(redis.renewed.wait(), timeout=2)
            key, = redis.data
            redis.data[key] = "new-owner"
            await asyncio.sleep(2)
            pytest.fail("writer continued after losing its lease")
    assert exc.value.errcode == CommonErr.UNAVAILABLE
    assert redis.data[key] == "new-owner"


@pytest.mark.parametrize("enabled", [True, False])
async def test_unavailable_redis_is_distinct_from_single_process(monkeypatch, enabled):
    async def unavailable(_key):
        return None

    monkeypatch.setattr(redis_mod, "get_redis", unavailable)
    monkeypatch.setattr(redis_mod, "is_enabled", lambda: enabled)
    monkeypatch.setattr(redis_mod, "is_secondary", lambda key: False)
    if enabled:
        with pytest.raises(BizError) as exc:
            async with locks.repo_lock("demo"):
                pytest.fail("Redis failure must not admit a writer")
        assert exc.value.errcode == CommonErr.UNAVAILABLE
    else:
        async with locks.repo_lock("demo"):
            with pytest.raises(BizError) as exc:
                async with locks.repo_lock("demo", wait_s=0):
                    pytest.fail("local writers overlapped")
            assert exc.value.errcode == CommonErr.TIMEOUT
        async with locks.repo_lock("demo", wait_s=0):
            pass


async def test_cancel_does_not_unlock_while_thread_is_writing(redis):
    started = asyncio.Event()
    finish = threading.Event()
    loop = asyncio.get_running_loop()

    def write():
        loop.call_soon_threadsafe(started.set)
        finish.wait(timeout=5)

    async def writer():
        async with locks.repo_lock("demo"):
            await locks.run_repo_write(write)

    task = asyncio.create_task(writer())
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        await asyncio.sleep(0)
        assert redis.data
        assert not task.done()
    finally:
        finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert redis.data == {}
