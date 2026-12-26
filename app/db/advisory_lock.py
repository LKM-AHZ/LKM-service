"""Serialize an online Alembic chain on the connection running its DDL."""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING

from sqlalchemy import bindparam, func, select

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

MIGRATION_KEY = 0x4C4B4D0000000001

logger = logging.getLogger(__name__)


@contextmanager
def migration_guard(
    connection: Connection,
    *,
    key: int,
    timeout: float = 120,
) -> Iterator[None]:
    """Hold a session lock across transactions and Alembic autocommit blocks."""
    if connection.dialect.name != "postgresql":
        raise RuntimeError("migration_guard requires PostgreSQL")
    if connection.in_transaction():
        raise RuntimeError("migration_guard requires an idle connection")
    if timeout < 0:
        raise ValueError("migration lock timeout must be nonnegative")
    acquired = False
    deadline = time.monotonic() + timeout
    try:
        while True:
            acquired = bool(
                connection.execute(
                    select(func.pg_catalog.pg_try_advisory_lock(bindparam("key"))),
                    {"key": key},
                ).scalar_one()
            )
            # This ends SQLAlchemy's implicit transaction, but the session
            # advisory lock remains held on this exact database connection.
            connection.commit()
            if acquired:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("another process is running this migration chain")
            time.sleep(min(0.3, remaining))
        yield
    finally:
        failed = sys.exc_info()[0] is not None
        if acquired:
            try:
                # Clear failed transactions before issuing the unlock query.
                connection.rollback()
                if connection.invalidated:
                    raise RuntimeError("migration lock connection was lost")
                unlocked = connection.execute(
                    select(func.pg_catalog.pg_advisory_unlock(bindparam("key"))),
                    {"key": key},
                ).scalar_one()
                connection.commit()
                if not unlocked:
                    raise RuntimeError("migration advisory lock was lost")
            except BaseException:
                # Do not return a session that may still own a lock to a pool.
                with suppress(Exception):
                    connection.invalidate()
                if not failed:
                    raise
                logger.warning(
                    "migration lock cleanup failed; preserving original error",
                    exc_info=True,
                )
        elif failed:
            # The server may have acquired the lock even if its response was
            # lost. Drop the physical session rather than reuse unknown state.
            with suppress(Exception):
                connection.invalidate()
