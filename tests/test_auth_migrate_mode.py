"""auth 进程 `LKM_MIGRATE_ON_START=false` 时只校验 schema，不执行迁移。"""

import pytest
from auth.config import settings as auth_settings
from auth.db import init as mod


async def test_verify_auth_schema_ready_accepts_matching_revision(monkeypatch):
    async def revision() -> str:
        return "abc123"

    monkeypatch.setattr(auth_settings, "use_alembic", True)
    monkeypatch.setattr(mod, "_schema_revision", revision)
    monkeypatch.setattr(mod, "_alembic_head", lambda: "abc123")

    await mod._verify_auth_schema_ready()


async def test_verify_auth_schema_ready_rejects_mismatch(monkeypatch):
    async def revision() -> str:
        return "old"

    monkeypatch.setattr(auth_settings, "use_alembic", True)
    monkeypatch.setattr(mod, "_schema_revision", revision)
    monkeypatch.setattr(mod, "_alembic_head", lambda: "new")

    with pytest.raises(RuntimeError, match="run the migrate Job"):
        await mod._verify_auth_schema_ready()


async def test_auth_migrate_on_start_false_only_verifies(monkeypatch):
    monkeypatch.setattr(auth_settings, "migrate_on_start", False)
    monkeypatch.setattr(auth_settings, "use_alembic", True)
    calls: list[str] = []

    async def fake_verify() -> None:
        calls.append("verify")

    async def fail_if_called(*_args, **_kwargs):
        raise AssertionError("migration must not run when migrate_on_start=false")

    monkeypatch.setattr(mod, "_verify_auth_schema_ready", fake_verify)
    monkeypatch.setattr(mod, "_run_auth_upgrade", fail_if_called)
    monkeypatch.setattr(mod, "_create_auth_all", fail_if_called)

    await mod._init_auth_db_schema()

    assert calls == ["verify"]
