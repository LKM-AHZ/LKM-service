"""`LKM_MIGRATE_ON_START=false` 时进程只校验 schema，不执行迁移/seed。"""

import pytest

from app.config import settings
from app.db import init_db as mod


async def test_verify_schema_ready_accepts_matching_revision(monkeypatch):
    async def revision() -> str:
        return "abc123"

    monkeypatch.setattr(settings, "use_alembic", True)
    monkeypatch.setattr(mod, "_schema_revision", revision)
    monkeypatch.setattr(mod, "_alembic_head", lambda: "abc123")

    await mod._verify_schema_ready()


async def test_verify_schema_ready_rejects_mismatch(monkeypatch):
    async def revision() -> str:
        return "old"

    monkeypatch.setattr(settings, "use_alembic", True)
    monkeypatch.setattr(mod, "_schema_revision", revision)
    monkeypatch.setattr(mod, "_alembic_head", lambda: "new")

    with pytest.raises(RuntimeError, match="run the migrate Job"):
        await mod._verify_schema_ready()


async def test_verify_schema_ready_rejects_missing_version(monkeypatch):
    async def revision() -> None:
        return None

    monkeypatch.setattr(settings, "use_alembic", True)
    monkeypatch.setattr(mod, "_schema_revision", revision)
    monkeypatch.setattr(mod, "_alembic_head", lambda: "new")

    with pytest.raises(RuntimeError, match="run the migrate Job"):
        await mod._verify_schema_ready()


async def test_migrate_on_start_false_only_verifies(monkeypatch):
    monkeypatch.setattr(settings, "migrate_on_start", False)
    monkeypatch.setattr(settings, "use_alembic", True)
    calls: list[str] = []

    async def fake_verify() -> None:
        calls.append("verify")

    async def fail_if_called(*_args, **_kwargs):
        raise AssertionError("migration/seed must not run when migrate_on_start=false")

    monkeypatch.setattr(mod, "_verify_schema_ready", fake_verify)
    monkeypatch.setattr(mod, "_run_upgrade", fail_if_called)
    monkeypatch.setattr(mod, "_seed_base_data", fail_if_called)

    await mod._init_db_schema()

    assert calls == ["verify"]


async def test_migrate_on_start_false_requires_alembic(monkeypatch):
    monkeypatch.setattr(settings, "migrate_on_start", False)
    monkeypatch.setattr(settings, "use_alembic", False)

    with pytest.raises(RuntimeError, match="LKM_USE_ALEMBIC=true"):
        await mod._verify_schema_ready()
