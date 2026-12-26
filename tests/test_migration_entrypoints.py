"""A migration CLI cannot succeed by merely verifying or running create_all."""

from unittest.mock import AsyncMock

import auth.db.migrate as authentication
import pytest
from auth.config import settings as auth_settings

import app.db.migrate as business
from app.config import settings as business_settings


@pytest.mark.parametrize(
    "module,settings,entry",
    [
        (business, business_settings, "init_db"),
        (authentication, auth_settings, "init_auth_db"),
    ],
)
@pytest.mark.parametrize(
    "alembic,start", [(False, True), (True, False), (False, False)]
)
def test_cli_rejects_non_upgrade_mode(
    monkeypatch, module, settings, entry, alembic, start
):
    runner = AsyncMock()
    monkeypatch.setattr(module, entry, runner)
    monkeypatch.setattr(settings, "use_alembic", alembic)
    monkeypatch.setattr(settings, "migrate_on_start", start)
    with pytest.raises(RuntimeError, match="requires"):
        module.main()
    runner.assert_not_called()


@pytest.mark.parametrize(
    "module,settings,entry",
    [
        (business, business_settings, "init_db"),
        (authentication, auth_settings, "init_auth_db"),
    ],
)
def test_cli_uses_signal_aware_runner(monkeypatch, module, settings, entry):
    initializer = AsyncMock()
    calls = []
    monkeypatch.setattr(settings, "use_alembic", True)
    monkeypatch.setattr(settings, "migrate_on_start", True)
    monkeypatch.setattr(module, entry, initializer)
    monkeypatch.setattr(module, "run_migration_job", calls.append)
    module.main()
    assert calls == [initializer]
    initializer.assert_not_called()
