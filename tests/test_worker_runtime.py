"""All worker processes must clean up after TERM without hiding real failures."""

import asyncio
import signal
from unittest.mock import AsyncMock

import pytest

from app import outbox_relay
from app import worker_runtime as runtime
from app.config import settings


@pytest.fixture
def signals(monkeypatch):
    handlers = {signal.SIGTERM: signal.SIG_DFL, signal.SIGINT: signal.SIG_DFL}

    def install(sig, handler):
        old = handlers[sig]
        handlers[sig] = handler
        return old

    monkeypatch.setattr(runtime.signal, "signal", install)
    monkeypatch.setattr(runtime.signal, "getsignal", handlers.__getitem__)
    monkeypatch.setattr(runtime, "setup_logging", lambda: None)
    return handlers


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_worker_signal_waits_for_subscribers_before_dependency_cleanup(
    monkeypatch,
    signals,
    signum,
):
    events = []

    async def worker():
        try:
            signals[signum](signum, None)
            await asyncio.sleep(0)
        finally:
            await asyncio.sleep(0)
            events.append("subscriber-stopped")

    async def cleanup():
        assert events == ["subscriber-stopped"]
        signals[signal.SIGTERM](signal.SIGTERM, None)
        await asyncio.sleep(0)
        events.append("dependencies-closed")

    monkeypatch.setattr(runtime, "_cleanup", cleanup)
    runtime.run_worker(worker)
    assert events == ["subscriber-stopped", "dependencies-closed"]
    assert set(signals.values()) == {signal.SIG_DFL}


def test_worker_error_is_preserved_after_cleanup(monkeypatch, signals):
    cleanup = AsyncMock()
    monkeypatch.setattr(runtime, "_cleanup", cleanup)

    async def worker():
        raise RuntimeError("consumer startup failed")

    with pytest.raises(RuntimeError, match="consumer startup failed"):
        runtime.run_worker(worker)
    cleanup.assert_awaited_once()
    assert set(signals.values()) == {signal.SIG_DFL}


def test_outbox_finishes_current_claim_before_releasing_lease(monkeypatch, signals):
    events = []
    redis = object()
    monkeypatch.setattr(settings, "message_bus", "rabbitmq")
    monkeypatch.setattr(settings, "rabbitmq_url", "amqp://test:secret@localhost/")
    monkeypatch.setattr(
        outbox_relay.redis_client,
        "get_redis",
        AsyncMock(return_value=redis),
    )
    monkeypatch.setattr(outbox_relay, "_acquire_lease", AsyncMock(return_value="owned"))
    monkeypatch.setattr(outbox_relay, "_renew_lease", AsyncMock(return_value=True))

    async def poll(*, can_publish):
        assert can_publish()
        signals[signal.SIGTERM](signal.SIGTERM, None)
        # The accepted publish is shielded, while new claims are disabled.
        async with asyncio.timeout(1):
            # 等待外部停止标志翻转；没有可等待的 Event，只能让出事件循环
            while can_publish():  # noqa: ASYNC110
                await asyncio.sleep(0)
        events.append("claim-settled")
        return 1

    async def release(client, token):
        assert client is redis and token == "owned"
        events.append("lease-released")

    async def cleanup():
        events.append("dependencies-closed")

    archive = AsyncMock()
    monkeypatch.setattr(outbox_relay, "relay_poll", poll)
    monkeypatch.setattr(outbox_relay, "archive_published", archive)
    monkeypatch.setattr(outbox_relay, "_release_lease", release)
    monkeypatch.setattr(runtime, "_cleanup", cleanup)
    runtime.run_worker(outbox_relay.run_outbox_loop)
    assert events == ["claim-settled", "lease-released", "dependencies-closed"]
    archive.assert_not_awaited()


async def test_one_failed_shutdown_step_does_not_skip_other_resources(monkeypatch):
    events = []

    def step(name, *, fail=False):
        async def close():
            events.append(name)
            if fail:
                raise RuntimeError("close failed")

        return close

    monkeypatch.setattr(runtime.lifecycle, "run_shutdown", step("plugins"))
    monkeypatch.setattr(
        runtime.metrics_relay,
        "stop_publisher",
        step("metrics", fail=True),
    )
    monkeypatch.setattr(runtime.bus_runtime, "shutdown", step("messaging"))
    monkeypatch.setattr(runtime.clickhouse, "close", step("clickhouse"))
    monkeypatch.setattr(runtime.redis_client, "close_redis", step("redis"))
    monkeypatch.setattr(runtime, "dispose_engine", step("database"))
    monkeypatch.setattr(runtime, "shutdown_tracing", lambda: events.append("tracing"))
    await runtime._cleanup()
    assert events == [
        "plugins",
        "metrics",
        "messaging",
        "clickhouse",
        "redis",
        "database",
        "tracing",
    ]
