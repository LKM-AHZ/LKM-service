"""Cancellation must drain synchronous DDL before outer lease cleanup."""

import asyncio
import contextlib
import signal
import threading

import auth.db.migration_runner as authentication
import pytest

import app.db.migration_runner as business


@pytest.fixture(params=[business, authentication], ids=["business", "auth"])
def runner(request):
    return request.param


@pytest.mark.asyncio
async def test_cancellation_keeps_outer_cleanup_after_thread_exit(runner):
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    events = []

    def upgrade():
        loop.call_soon_threadsafe(entered.set)
        if not release.wait(timeout=5):
            raise TimeoutError("test did not release migration thread")
        events.append("thread-exited")

    async def initialize():
        try:
            await runner.run_upgrade(upgrade)
            events.append("seeded")
        finally:
            events.append("lease-released")

    task = asyncio.create_task(initialize())
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()  # a second cancellation also cannot release early
        await asyncio.sleep(0)
        assert events == []
        assert not task.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert events == ["thread-exited", "lease-released"]


@pytest.mark.asyncio
async def test_upgrade_error_is_not_swallowed(runner):
    def upgrade():
        raise RuntimeError("DDL failed")

    with pytest.raises(RuntimeError, match="DDL failed"):
        await runner.run_upgrade(upgrade)


@pytest.mark.asyncio
async def test_failure_during_cancellation_is_observed(runner, caplog):
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def upgrade():
        loop.call_soon_threadsafe(entered.set)
        if not release.wait(timeout=5):
            raise TimeoutError("test did not release migration thread")
        raise RuntimeError("DDL failed during shutdown")

    task = asyncio.create_task(runner.run_upgrade(upgrade))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        task.cancel()
        await asyncio.sleep(0)
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert "DDL failed during shutdown" in caplog.text


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_job_signal_runs_cleanup_and_restores_handlers(runner, monkeypatch, signum):
    handlers = {signal.SIGTERM: signal.SIG_DFL, signal.SIGINT: signal.SIG_DFL}
    events = []

    def install(sig, callback):
        old = handlers[sig]
        handlers[sig] = callback
        return old

    monkeypatch.setattr(runner.signal, "signal", install)
    monkeypatch.setattr(runner.signal, "getsignal", handlers.__getitem__)

    async def initialize():
        try:
            handlers[signum](signum, None)
            await asyncio.sleep(0)
            events.append("success")
        finally:
            # Repeated TERM/INT must not cancel the cleanup's awaits.
            handlers[signal.SIGTERM](signal.SIGTERM, None)
            await asyncio.sleep(0)
            events.append("cleanup")

    with pytest.raises(SystemExit) as stopped:
        runner.run_migration_job(initialize)
    assert stopped.value.code == 128 + signum
    assert events == ["cleanup"]
    assert handlers == {
        signal.SIGTERM: signal.SIG_DFL,
        signal.SIGINT: signal.SIG_DFL,
    }


def test_job_cannot_report_success_after_swallowed_cancellation(runner, monkeypatch):
    handlers = {}

    def install(sig, callback):
        old = handlers.get(sig, signal.SIG_DFL)
        handlers[sig] = callback
        return old

    monkeypatch.setattr(runner.signal, "signal", install)
    monkeypatch.setattr(
        runner.signal,
        "getsignal",
        lambda sig: handlers.get(sig, signal.SIG_DFL),
    )

    async def initialize():
        handlers[signal.SIGTERM](signal.SIGTERM, None)
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(0)

    with pytest.raises(SystemExit) as stopped:
        runner.run_migration_job(initialize)
    assert stopped.value.code == 143
