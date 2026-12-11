"""Keep migration resources alive until synchronous Alembic work has stopped."""

from __future__ import annotations

import asyncio
import logging
import signal
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)


async def run_upgrade(upgrade: Callable[[], None]) -> None:
    # Cancelling to_thread only cancels its awaiter, never the database work.
    # Keep the caller (and its Redis renewer) alive until the connection closes.
    worker = asyncio.create_task(asyncio.to_thread(upgrade))
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        logger.info("Migration interrupted; waiting for database work to finish")
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except BaseException:
                break
        try:
            worker.result()
        except BaseException:
            logger.exception("Migration failed while shutting down")
        # Do not seed data or report success after an interrupted upgrade.
        raise


def run_migration_job(initialize: Callable[[], Awaitable[None]]) -> None:
    """Turn TERM/INT into cancellation, drain Alembic, then exit unsuccessfully.

    The Pod's termination grace period remains the hard limit. Repeated signals
    must not interrupt lease cleanup after the first cancellation.
    """
    received: int | None = None

    async def run() -> None:
        task = asyncio.current_task()
        assert task is not None

        def stop(signum: int, _frame: object) -> None:
            nonlocal received
            if received is None:
                received = signum
                task.cancel()

        previous = {}
        try:
            for signum in (signal.SIGTERM, signal.SIGINT):
                previous[signum] = signal.signal(signum, stop)
            await initialize()
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)

    try:
        asyncio.run(run())
    except asyncio.CancelledError:
        if received is None:
            raise
    if received is not None:
        raise SystemExit(128 + received)
