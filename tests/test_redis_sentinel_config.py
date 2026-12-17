"""主 Redis 客户端在配置 Sentinel 时必须走 Sentinel，否则保持 URL 行为。"""

from pydantic import SecretStr

import app.redis as redis_mod
from app.config import settings


class _FakeMaster:
    def __init__(self) -> None:
        self.pinged = False
        self.closed = False

    async def ping(self) -> bool:
        self.pinged = True
        return True

    async def aclose(self) -> None:
        self.closed = True


class _FakeSentinel:
    last: "_FakeSentinel | None" = None

    def __init__(self, hosts, **kwargs) -> None:
        _FakeSentinel.last = self
        self.hosts = hosts
        self.kwargs = kwargs
        self.master = _FakeMaster()
        self.master_args: tuple | None = None

    def master_for(self, name, **kwargs):
        self.master_args = (name, kwargs)
        return self.master


async def test_primary_uses_url_when_sentinel_disabled(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", SecretStr("redis://localhost:6379/0"))
    monkeypatch.setattr(settings, "redis_sentinel_hosts", "")
    monkeypatch.setattr(settings, "redis_sentinel_master", "")
    calls: list[str] = []

    async def fake_connect(url: str):
        calls.append(url)
        return "url-client"

    monkeypatch.setattr(redis_mod, "_connect", fake_connect)

    assert await redis_mod._connect_primary() == "url-client"
    assert calls == ["redis://localhost:6379/0"]


async def test_primary_uses_sentinel_when_configured(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", SecretStr("redis://:pw@ignored:6379/2"))
    monkeypatch.setattr(
        settings, "redis_sentinel_hosts", "sentinel-0:26379,sentinel-1:26379"
    )
    monkeypatch.setattr(settings, "redis_sentinel_master", "lkm-master")
    monkeypatch.setattr(settings, "redis_sentinel_password", SecretStr("sentinel-pw"))
    monkeypatch.setattr(redis_mod, "Sentinel", _FakeSentinel)

    client = await redis_mod._connect_primary()

    fake = _FakeSentinel.last
    assert fake is not None
    assert fake.hosts == [("sentinel-0", 26379), ("sentinel-1", 26379)]
    assert fake.master_args is not None
    name, kwargs = fake.master_args
    assert name == "lkm-master"
    assert kwargs["password"] == "pw"
    assert kwargs["db"] == 2
    assert client is fake.master
    assert fake.master.pinged is True
