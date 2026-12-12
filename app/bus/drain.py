"""Finish an accepted delivery before a cancelled subscriber closes its channel."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from app.config import settings

logger = logging.getLogger("lkm.messaging")
T = TypeVar("T")


async def finish_delivery(
    delivery: Awaitable[T],
    *,
    on_stop: Callable[[], None] | None = None,
) -> T:
    task = asyncio.ensure_future(delivery)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if on_stop is not None:
            on_stop()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + settings.worker_shutdown_timeout_s
        logger.info("Subscriber stopping; draining its accepted delivery")
        while not task.done():
            remaining = deadline - loop.time()
            if remaining <= 0:
                logger.warning("Worker drain timed out; cancelling accepted delivery")
                task.cancel()
                break
            try:
                await asyncio.wait({task}, timeout=remaining)
            except asyncio.CancelledError:
                # A repeated process/task cancellation must not close the channel
                # while the handler still owns a transaction or is sending an ack.
                continue
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Accepted delivery failed during worker shutdown")
        raise
