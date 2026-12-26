"""Stopping a subscriber keeps accepted work and acknowledgements alive."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.bus import consumer
from app.bus import topics as bus_topics
from app.bus.drain import finish_delivery
from app.bus.transports import rabbitmq
from app.config import settings


async def test_cancellation_waits_for_ack_and_ignores_repeated_cancel():
    entered = asyncio.Event()
    handler_done = asyncio.Event()
    ack_started = asyncio.Event()
    ack_done = asyncio.Event()
    events = []

    async def deliver():
        entered.set()
        await handler_done.wait()
        events.append("handled")
        ack_started.set()
        await ack_done.wait()
        events.append("acked")

    task = asyncio.create_task(finish_delivery(deliver()))
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        handler_done.set()
        await asyncio.wait_for(ack_started.wait(), timeout=1)
        task.cancel()
        await asyncio.sleep(0)
        assert events == ["handled"]
        assert not task.done()
    finally:
        handler_done.set()
        ack_done.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert events == ["handled", "acked"]


async def test_deadline_cancels_delivery_but_waits_for_transaction_cleanup(monkeypatch):
    monkeypatch.setattr(settings, "worker_shutdown_timeout_s", 0.001)
    entered = asyncio.Event()
    cleanup_started = asyncio.Event()
    cleanup_done = asyncio.Event()
    events = []

    async def deliver():
        try:
            entered.set()
            await asyncio.Event().wait()
            events.append("acked")
        finally:
            cleanup_started.set()
            await cleanup_done.wait()
            events.append("rollback")

    task = asyncio.create_task(finish_delivery(deliver()))
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        await asyncio.wait_for(cleanup_started.wait(), timeout=1)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        assert events == []
    finally:
        cleanup_done.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert events == ["rollback"]


async def test_non_shutdown_failure_still_reaches_subscriber():
    async def deliver():
        raise RuntimeError("channel closed during ack")

    with pytest.raises(RuntimeError, match="during ack"):
        await finish_delivery(deliver())


async def test_delivery_failure_during_drain_is_observed(caplog):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def deliver():
        entered.set()
        await release.wait()
        raise RuntimeError("ack lost on broker disconnect")

    task = asyncio.create_task(finish_delivery(deliver()))
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        await asyncio.sleep(0)
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert "ack lost on broker disconnect" in caplog.text


async def test_rabbitmq_closes_channel_only_after_accepted_message_ack(monkeypatch):
    entered = asyncio.Event()
    handler_done = asyncio.Event()
    ack_started = asyncio.Event()
    ack_done = asyncio.Event()
    events = []

    async def ack():
        ack_started.set()
        await ack_done.wait()
        events.append("acked")

    message = SimpleNamespace(
        body=b'{"fn":"apply_point","args":["u1"]}',
        headers={},
        message_id="event-1",
        ack=AsyncMock(side_effect=ack),
        reject=AsyncMock(),
    )

    class Iterator:
        def __aiter__(self):
            return self

        async def __anext__(self):
            if entered.is_set():
                pytest.fail("must not fetch another message after shutdown")
            return message

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            events.append("iterator-closed")

    queue = SimpleNamespace(iterator=Iterator)
    channel = SimpleNamespace(
        set_qos=AsyncMock(),
        get_queue=AsyncMock(return_value=queue),
    )

    async def close():
        events.append("connection-closed")

    connection = SimpleNamespace(
        channel=AsyncMock(return_value=channel),
        close=AsyncMock(side_effect=close),
    )
    monkeypatch.setattr(
        rabbitmq.aio_pika,
        "connect_robust",
        AsyncMock(return_value=connection),
    )
    monkeypatch.setattr(rabbitmq, "_topology", AsyncMock())

    async def handler(_payload, _meta):
        entered.set()
        await handler_done.wait()

    task = asyncio.create_task(
        rabbitmq.run_subscription(bus_topics.SUB_POINTS_STATS, handler),
    )
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        await asyncio.sleep(0)
        assert events == []
        handler_done.set()
        await asyncio.wait_for(ack_started.wait(), timeout=1)
        assert events == []
        assert not task.done()
    finally:
        handler_done.set()
        ack_done.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert events == ["acked", "iterator-closed", "connection-closed"]
    message.reject.assert_not_awaited()


def test_pulsar_message_received_after_stop_is_not_dispatched(monkeypatch):
    stop = threading.Event()
    message = object()
    receiver = SimpleNamespace(
        negative_acknowledge=lambda msg: rejected.append(msg),
        close=lambda: None,
    )
    rejected = []

    def receive(**_kwargs):
        stop.set()
        return message

    receiver.receive = receive
    monkeypatch.setattr(consumer, "_create_consumer_sync", lambda _sub: receiver)

    def unexpected_handler(*_args):
        pytest.fail("must not dispatch a post-stop delivery")

    monkeypatch.setattr(consumer, "_handle_message", unexpected_handler)
    consumer._receive_loop(bus_topics.SUB_POINTS_STATS, unexpected_handler, None, stop)
    assert rejected == [message]


async def test_pulsar_drain_waits_for_a_cancelled_handlers_finally(monkeypatch):
    stop = threading.Event()
    entered = asyncio.Event()
    cleanup_started = asyncio.Event()
    cleanup_done = asyncio.Event()
    events = []

    async def handler():
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            cleanup_started.set()
            await cleanup_done.wait()
            events.append("rollback")

    task = asyncio.create_task(handler())
    await asyncio.wait_for(entered.wait(), timeout=1)

    class Receiver:
        def join(self, timeout):
            assert stop.is_set()
            events.append(("joined", timeout))

        def is_alive(self):
            return False

    monkeypatch.setattr(settings, "worker_shutdown_timeout_s", 0.1)
    drain = asyncio.create_task(consumer._stop_receiver(Receiver(), stop, {task}))
    try:
        await asyncio.wait_for(cleanup_started.wait(), timeout=1)
        assert not drain.done()
    finally:
        cleanup_done.set()
        await drain
    assert events == [("joined", 0.1), "rollback"]
