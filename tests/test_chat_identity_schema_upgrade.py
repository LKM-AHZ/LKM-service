"""Identity rename must preserve data on both baseline/create_all paths."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from auth.db.chat_accounts import CHAT_ACCOUNT_RENAME_SQL, CHAT_ACCOUNT_VIEW_SQL
from auth.models import TinodeLink
from tests.conftest import auth_user_uid


async def test_existing_physical_legacy_table_is_renamed_without_copying(auth_db):
    user = await auth_user_uid(auth_db, username="legacy-chat", nickname="Legacy")
    auth_db.add(TinodeLink(user_id=user.id, tinode_uid="legacy-uid"))
    await auth_db.flush()
    await auth_db.execute(text("DROP VIEW IF EXISTS tinode_links"))
    await auth_db.execute(text("ALTER TABLE chat_account_links RENAME TO tinode_links"))
    await auth_db.execute(text(CHAT_ACCOUNT_RENAME_SQL))
    await auth_db.execute(text(CHAT_ACCOUNT_VIEW_SQL))
    # A second startup is a no-op and still exposes the same legacy mapping.
    await auth_db.execute(text(CHAT_ACCOUNT_RENAME_SQL))
    await auth_db.execute(text(CHAT_ACCOUNT_VIEW_SQL))
    row = (await auth_db.execute(text("SELECT user_id, tinode_uid FROM tinode_links"))).one()
    assert row.user_id == user.id
    assert row.tinode_uid == "legacy-uid"


async def test_current_metadata_baseline_does_not_require_legacy_table(auth_db):
    await auth_db.execute(text("DROP VIEW IF EXISTS tinode_links"))
    await auth_db.execute(text(CHAT_ACCOUNT_RENAME_SQL))
    await auth_db.execute(text(CHAT_ACCOUNT_VIEW_SQL))
    kind = await auth_db.scalar(text("SELECT relkind::text FROM pg_class WHERE oid=to_regclass('tinode_links')"))
    assert kind == "v"


async def test_two_physical_identity_tables_refuse_silent_split(auth_db):
    with pytest.raises(DBAPIError):
        async with auth_db.begin_nested():
            await auth_db.execute(text("DROP VIEW IF EXISTS tinode_links"))
            await auth_db.execute(text("CREATE TABLE tinode_links (user_id UUID PRIMARY KEY, tinode_uid VARCHAR(32))"))
            await auth_db.execute(text(CHAT_ACCOUNT_RENAME_SQL))
