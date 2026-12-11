"""跨副本的 blog 裸仓库写锁。"""

import asyncio

import app.modules.blog.locks as locks
import app.redis as redis_mod


class _FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def set(self, key, value, *, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True

    async def eval(self, script, numkeys, key, token):
        if self.data.get(key) == token:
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
