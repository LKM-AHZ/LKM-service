"""Signal-aware process entry point shared by consumers and the outbox relay."""

from __future__ import annotations

import asyncio
import logging
import signal
from collections.abc import Awaitable, Callable

from app import clickhouse, lifecycle, metrics_relay
from app import redis as redis_client
from app.bus import runtime as bus_runtime
from app.db.session import dispose_engine
from app.logging import setup_logging
from app.tracing import shutdown_tracing

logger = logging.getLogger("lkm.worker")


async def _cleanup() -> None:
    # Subscribers must have stopped before disposing pools used by their handlers.
    for name, close in (
        ("plugins", lifecycle.run_shutdown),
        ("metrics", metrics_relay.stop_publisher),
        ("messaging", bus_runtime.shutdown),
        ("clickhouse", clickhouse.close),
        ("redis", redis_client.close_redis),
        ("database", dispose_engine),
    ):
        try:
            await close()
        except Exception:
            logger.exception("Worker shutdown step failed name=%s", name)
    try:
        shutdown_tracing()
    except Exception:
        logger.exception("Worker tracing shutdown failed")


def run_worker(main: Callable[[], Awaitable[None]]) -> None:
    """Cancel the worker once on TERM/INT and keep its loop alive for cleanup."""
    setup_logging()

    async def serve() -> None:
        task = asyncio.ensure_future(main())
        stopping = False

        def stop(signum: int, _frame: object) -> None:
            nonlocal stopping
            if not stopping:
                stopping = True
                logger.info("Worker received signal %s; stopping subscriptions", signum)
                task.cancel()

        previous = {}
        try:
            for signum in (signal.SIGTERM, signal.SIGINT):
                previous[signum] = signal.signal(signum, stop)
            try:
                await task
            except asyncio.CancelledError:
                if not stopping:
                    raise
        finally:
            try:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                await _cleanup()
            finally:
                for signum, handler in previous.items():
                    signal.signal(signum, handler)

    asyncio.run(serve())
