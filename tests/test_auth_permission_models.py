"""Schema behavior for the auth-owned permission tables."""

import pytest
from sqlalchemy.exc import IntegrityError

from auth.models import PlatformAccount, RolePermission


async def test_platform_account_roundtrip(auth_db):
    account = PlatformAccount(
        platform="discord", platform_user_id="123456789", display_name="ops"
    )
    auth_db.add(account)
    await auth_db.commit()

    stored = await auth_db.get(PlatformAccount, account.id)
    assert stored is not None
    assert stored.platform == "discord"
    assert stored.platform_user_id == "123456789"
    assert stored.role_name == "platform:member"
    assert stored.status == "active"
    assert stored.created_at is not None


async def test_platform_account_identity_is_unique(auth_db):
    auth_db.add(PlatformAccount(platform="qq", platform_user_id="10001"))
    await auth_db.commit()

    auth_db.add(PlatformAccount(platform="qq", platform_user_id="10001"))
    with pytest.raises(IntegrityError):
        await auth_db.commit()


async def test_role_permission_is_unique(auth_db):
    auth_db.add(RolePermission(role_name="platform:member", permission="bot.tool.member"))
    await auth_db.commit()

    auth_db.add(RolePermission(role_name="platform:member", permission="bot.tool.member"))
    with pytest.raises(IntegrityError):
        await auth_db.commit()
