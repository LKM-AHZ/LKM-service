"""Online migration DDL is serialized on PostgreSQL, even without Redis."""

import asyncio
from types import SimpleNamespace

import auth.db.advisory_lock as auth_lock
import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

import app.db.advisory_lock as service_lock


class Server:
    def __init__(self):
        self.owners = {}


class Connection:
    def __init__(self, server):
        self.server = server
        self.dialect = SimpleNamespace(name="postgresql")
        self.transaction = False
        self.invalidated = False
        self.fail_unlock = False
        self.calls = []

    def in_transaction(self):
        return self.transaction

    def execute(self, statement, params):
        self.transaction = True
        key = params["key"]
        if "pg_try_advisory_lock" in str(statement):
            self.calls.append("acquire")
            if self.server.owners.get(key) not in (None, self):
                return SimpleNamespace(scalar_one=lambda: False)
            self.server.owners[key] = self
            return SimpleNamespace(scalar_one=lambda: True)
        self.calls.append("unlock")
        if self.fail_unlock:
            raise OSError("unlock connection failure")
        owned = self.server.owners.get(key) is self
        if owned:
            del self.server.owners[key]
        return SimpleNamespace(scalar_one=lambda: owned)

    def commit(self):
        self.transaction = False

    def rollback(self):
        self.transaction = False

    def invalidate(self):
        self.invalidated = True
        self.server.owners = {
            k: v for k, v in self.server.owners.items() if v is not self
        }


@pytest.mark.parametrize("module", [service_lock, auth_lock])
def test_competing_session_cannot_enter_same_migration_chain(module):
    server = Server()
    first, second = Connection(server), Connection(server)
    with module.migration_guard(first, key=module.MIGRATION_KEY):
        assert not first.in_transaction()
        # Alembic autocommit does not release a session advisory lock.
        first.commit()
        with (
            pytest.raises(TimeoutError),
            module.migration_guard(second, key=module.MIGRATION_KEY, timeout=0),
        ):
            pytest.fail("second DDL writer entered")
        assert server.owners[module.MIGRATION_KEY] is first
    assert not server.owners


def test_auth_and_business_chains_have_distinct_keys():
    assert service_lock.MIGRATION_KEY != auth_lock.MIGRATION_KEY
    server = Server()
    first, second = Connection(server), Connection(server)
    with (
        service_lock.migration_guard(first, key=service_lock.MIGRATION_KEY),
        auth_lock.migration_guard(second, key=auth_lock.MIGRATION_KEY),
    ):
        assert len(server.owners) == 2
    assert not server.owners


@pytest.mark.parametrize("module", [service_lock, auth_lock])
def test_cleanup_failure_keeps_original_ddl_error_and_discards_session(module):
    server = Server()
    connection = Connection(server)
    connection.fail_unlock = True
    with (
        pytest.raises(ValueError, match="DDL failed"),
        module.migration_guard(connection, key=module.MIGRATION_KEY),
    ):
        connection.transaction = True
        raise ValueError("DDL failed")
    assert connection.invalidated and not server.owners


@pytest.mark.parametrize("module", [service_lock, auth_lock])
def test_cleanup_failure_after_success_is_not_silently_ignored(module):
    connection = Connection(Server())
    connection.fail_unlock = True
    with (
        pytest.raises(OSError),
        module.migration_guard(connection, key=module.MIGRATION_KEY),
    ):
        pass
    assert connection.invalidated


def test_lock_can_be_acquired_after_another_session_finishes(monkeypatch):
    server = Server()
    server.owners[service_lock.MIGRATION_KEY] = "other"
    connection = Connection(server)
    monkeypatch.setattr(service_lock.time, "monotonic", lambda: 0)
    monkeypatch.setattr(
        service_lock.time, "sleep", lambda _seconds: server.owners.clear()
    )
    with service_lock.migration_guard(connection, key=service_lock.MIGRATION_KEY):
        assert connection.calls == ["acquire", "acquire"]
    assert connection.calls[-1] == "unlock"


def test_existing_transaction_is_not_committed_or_rolled_back():
    connection = Connection(Server())
    connection.transaction = True
    with (
        pytest.raises(RuntimeError, match="idle"),
        service_lock.migration_guard(connection, key=service_lock.MIGRATION_KEY),
    ):
        pass
    assert connection.transaction and connection.calls == []


@pytest.mark.integration
@pytest.mark.parametrize("module", [service_lock, auth_lock])
async def test_postgres_session_lock_spans_commit_and_blocks_other_session(db, module):
    # Use the fixture's private test database. No tables or application rows are changed.
    url = db.get_bind().engine.url.set(drivername="postgresql+psycopg2")

    def exercise():
        engine = create_engine(url, poolclass=NullPool)
        try:
            with (
                engine.connect() as first,
                engine.connect() as second,
                module.migration_guard(first, key=module.MIGRATION_KEY),
            ):
                first.commit()
                first.rollback()
                with (
                    pytest.raises(TimeoutError),
                    module.migration_guard(second, key=module.MIGRATION_KEY, timeout=0),
                ):
                    pytest.fail("concurrent PostgreSQL migration entered")
            with (
                engine.connect() as next_session,
                module.migration_guard(
                    next_session, key=module.MIGRATION_KEY, timeout=0
                ),
            ):
                pass
        finally:
            engine.dispose()

    await asyncio.to_thread(exercise)
