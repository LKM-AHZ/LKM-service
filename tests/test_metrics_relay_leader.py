"""metrics_relay 聚合者用 Redis 租约选主，避免多副本重复计数。"""

import app.metrics_relay as mod


class _FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.expires: dict[str, int] = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, *, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = value
        if ex is not None:
            self.expires[key] = ex
        return True

    async def expire(self, key, ttl):
        self.expires[key] = ttl
        return True

    async def eval(self, script, numkeys, key, token, ttl):
        if self.data.get(key) == token:
            self.expires[key] = ttl
            return 1
        return 0


async def test_only_one_leader_wins(monkeypatch):
    monkeypatch.setattr(mod, "_leader_token", None)
    client = _FakeRedis()

    assert await mod._acquire_leader(client, token="a") is True
    assert await mod._acquire_leader(client, token="b") is False
    assert mod._leader_token == "a"


async def test_leader_renews_lease(monkeypatch):
    monkeypatch.setattr(mod, "_leader_token", None)
    client = _FakeRedis()

    assert await mod._acquire_leader(client, token="a") is True
    assert await mod._acquire_leader(client, token="a") is True
    assert client.expires[mod._LEADER_KEY] == mod._LEADER_TTL_S


async def test_leader_steps_down_after_key_lost(monkeypatch):
    monkeypatch.setattr(mod, "_leader_token", None)
    client = _FakeRedis()

    assert await mod._acquire_leader(client, token="a") is True
    client.data.pop(mod._LEADER_KEY)
    client.data[mod._LEADER_KEY] = "b"

    assert await mod._acquire_leader(client, token="a") is False
    assert mod._leader_token is None


async def test_first_leader_pass_seeds_baseline(monkeypatch):
    seen: list[bool] = []

    async def acquire(_client, **_kwargs) -> bool:
        return True

    async def collect(*, seed_only: bool = False) -> None:
        seen.append(seed_only)

    async def get_redis(_key=None):
        return object()

    monkeypatch.setattr(mod, "_was_leader", False)
    monkeypatch.setattr(mod, "_acquire_leader", acquire)
    monkeypatch.setattr(mod, "collect_once", collect)
    monkeypatch.setattr(mod.redis_client, "get_redis", get_redis)

    await mod._report_once()
    await mod._report_once()

    assert seen == [True, False]
