"""Both HTTP services release partial Sentinel clients on failed discovery."""

import asyncio
from unittest.mock import AsyncMock, Mock

import auth.redis as auth_redis
import pytest

import app.redis as service_redis


@pytest.mark.parametrize("module", [service_redis, auth_redis])
@pytest.mark.parametrize("failure", [OSError, asyncio.CancelledError])
async def test_failed_discovery_closes_master_and_sentinel_pools(
    monkeypatch, module, failure
):
    master = Mock(ping=AsyncMock(side_effect=failure()), aclose=AsyncMock())
    observers = [Mock(aclose=AsyncMock()), Mock(aclose=AsyncMock())]
    sentinel = Mock(master_for=Mock(return_value=master), sentinels=observers)
    monkeypatch.setattr(module, "Sentinel", Mock(return_value=sentinel))
    if failure is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            await module._connect_sentinel([("sentinel", 26379)], "mymaster", "", "")
    else:
        assert (
            await module._connect_sentinel([("sentinel", 26379)], "mymaster", "", "")
            is None
        )
    master.aclose.assert_awaited_once()
    for observer in observers:
        observer.aclose.assert_awaited_once()
