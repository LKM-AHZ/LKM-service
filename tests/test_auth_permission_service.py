"""Evaluation semantics for auth-owned role grants."""

import pytest

from auth.models import PlatformAccount, Profile, RolePermission, User, UserRole
from auth.service_permissions import (
    check_role_permission,
    import_role_permissions,
    permissions_of_roles,
    resolve_platform_account,
    resolve_user_permissions,
    set_role_permission,
)


async def _grant(auth_db, role: str, *points: str) -> None:
    for point in points:
        auth_db.add(RolePermission(role_name=role, permission=point))
    await auth_db.commit()


async def test_platform_member_gets_member_points(auth_db):
    await _grant(
        auth_db,
        "platform:member",
        "bot.command.member",
        "bot.tool.member",
    )
    auth_db.add(
        PlatformAccount(platform="discord", platform_user_id="1", role_name="platform:member")
    )
    await auth_db.commit()

    snapshot = await resolve_platform_account(
        auth_db, platform="discord", platform_user_id="1"
    )

    assert snapshot["registered"] is True
    assert snapshot["status"] == "active"
    assert snapshot["roles"] == ("platform:member",)
    assert set(snapshot["permissions"]) == {
        "bot.command.member",
        "bot.tool.member",
    }


async def test_platform_admin_gets_message_points(auth_db):
    await _grant(
        auth_db,
        "platform:admin",
        "bot.command.member",
        "bot.command.admin",
        "bot.tool.member",
        "bot.tool.admin",
    )
    auth_db.add(
        PlatformAccount(platform="qq", platform_user_id="2", role_name="platform:admin")
    )
    await auth_db.commit()

    snapshot = await resolve_platform_account(
        auth_db, platform="qq", platform_user_id="2"
    )

    assert set(snapshot["permissions"]) == {
        "bot.command.member",
        "bot.command.admin",
        "bot.tool.member",
        "bot.tool.admin",
    }


async def test_disabled_platform_account_has_no_permissions(auth_db):
    await _grant(auth_db, "platform:admin", "bot.command.admin")
    auth_db.add(
        PlatformAccount(
            platform="qq",
            platform_user_id="3",
            role_name="platform:admin",
            status="disabled",
        )
    )
    await auth_db.commit()

    snapshot = await resolve_platform_account(
        auth_db, platform="qq", platform_user_id="3"
    )

    assert snapshot["registered"] is True
    assert snapshot["status"] == "disabled"
    assert snapshot["permissions"] == ()


async def test_unregistered_platform_account_defaults_to_member(auth_db):
    await _grant(auth_db, "platform:member", "bot.tool.member")

    snapshot = await resolve_platform_account(
        auth_db, platform="discord", platform_user_id="missing"
    )

    assert snapshot["registered"] is False
    assert snapshot["roles"] == ("platform:member",)
    assert snapshot["permissions"] == ("bot.tool.member",)


def _make_user(account_level: str, role: str, username: str) -> User:
    user = User(
        username=username,
        hashed_password="x",
        account_level=account_level,
    )
    user.profile = Profile(role=role, nickname=username)
    return user


async def test_user_selected_roles_narrow_permissions(auth_db):
    await _grant(
        auth_db,
        "normal:member",
        "member.comment_create",
    )
    await _grant(
        auth_db,
        "normal:columnist",
        "columns.publish",
    )
    user = _make_user("normal", "member", "selected")
    auth_db.add(user)
    await auth_db.commit()
    auth_db.add(UserRole(user_id=user.id, role_name="normal:columnist"))
    await auth_db.commit()

    snapshot = await resolve_user_permissions(
        auth_db, user_id=user.id, selected_roles=("normal:member",)
    )

    assert set(snapshot["permissions"]) == {"member.comment_create"}
    assert set(snapshot["roles"]) == {"normal:member"}


async def test_user_cannot_select_unassigned_role(auth_db):
    user = _make_user("normal", "member", "escalate")
    auth_db.add(user)
    await auth_db.commit()

    with pytest.raises(ValueError):
        await resolve_user_permissions(
            auth_db, user_id=user.id, selected_roles=("admin:super_admin",)
        )


async def test_check_role_permission_unknown_role_is_false(auth_db):
    assert (
        await check_role_permission(
            auth_db, role="platform:ghost", permission="bot.tool.member"
        )
        is False
    )


async def test_set_role_permission_is_idempotent(auth_db):
    assert (
        await set_role_permission(
            auth_db,
            role="platform:member",
            permission="bot.tool.member",
            enabled=True,
        )
        is True
    )
    assert (
        await set_role_permission(
            auth_db,
            role="platform:member",
            permission="bot.tool.member",
            enabled=True,
        )
        is False
    )
    assert await permissions_of_roles(auth_db, ("platform:member",)) == (
        "bot.tool.member",
    )


async def test_import_role_permissions_is_idempotent(auth_db):
    rows = [("platform:member", "bot.command.member", True)]
    assert await import_role_permissions(auth_db, rows) == 1
    assert await import_role_permissions(auth_db, rows) == 0
