"""auth Redis 客户端同样支持 Sentinel 发现。"""

import auth.redis as redis_mod
from auth.config import settings
from pydantic import SecretStr


class _FakeMaster:
    async def ping(self) -> bool:
        return True

    async def aclose(self) -> None:
        pass


class _FakeSentinel:
    last: "_FakeSentinel | None" = None

    def __init__(self, hosts, **kwargs) -> None:
        _FakeSentinel.last = self
        self.hosts = hosts
        self.master_args: tuple | None = None

    def master_for(self, name, **kwargs):
        self.master_args = (name, kwargs)
        return _FakeMaster()


async def test_auth_primary_uses_sentinel_when_configured(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", SecretStr("redis://:pw@ignored:6379/3"))
    monkeypatch.setattr(settings, "redis_sentinel_hosts", "s0:26379")
    monkeypatch.setattr(settings, "redis_sentinel_master", "lkm-master")
    monkeypatch.setattr(settings, "redis_sentinel_password", SecretStr(""))
    monkeypatch.setattr(redis_mod, "Sentinel", _FakeSentinel)

    assert await redis_mod._connect_primary() is not None
    fake = _FakeSentinel.last
    assert fake is not None and fake.hosts == [("s0", 26379)]
    name, kwargs = fake.master_args
    assert name == "lkm-master"
    assert kwargs["password"] == "pw"
    assert kwargs["db"] == 3
