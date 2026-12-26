"""Contract between the service permission enum and auth's central catalog."""

from auth import permissions as auth_permissions

from app.modules.rbac import permissions as service_permissions


def _values(enum_cls) -> set[str]:
    return {item.value for item in enum_cls}


def test_catalog_is_superset_of_service_points():
    assert _values(service_permissions.Permission) <= _values(
        auth_permissions.Permission
    )


def test_platform_roles_have_exact_message_permissions():
    member = set(auth_permissions.DEFAULT_GRANTS["platform:member"])
    admin = set(auth_permissions.DEFAULT_GRANTS["platform:admin"])
    assert member == {"bot.command.member", "bot.tool.member"}
    assert admin == {
        "bot.command.member",
        "bot.command.admin",
        "bot.tool.member",
        "bot.tool.admin",
    }
    assert not any(point.startswith("bot.dashboard.") for point in member | admin)


def test_admin_roles_get_dashboard_and_account_management():
    dashboard_points = {
        point
        for point in _values(auth_permissions.Permission)
        if point.startswith("bot.dashboard.")
    }
    admin_roles = [
        role for role in auth_permissions.DEFAULT_GRANTS if role.startswith("admin:")
    ]
    assert admin_roles
    for role in admin_roles:
        granted = set(auth_permissions.DEFAULT_GRANTS[role])
        assert {"platform.account.read", "platform.account.manage"} <= granted
        assert dashboard_points <= granted


def test_super_admin_gets_everything():
    assert set(auth_permissions.DEFAULT_GRANTS["admin:super_admin"]) == set(
        auth_permissions.ALL_PERMISSIONS
    )


def test_platform_role_set():
    assert (
        frozenset({"platform:member", "platform:admin"})
        == auth_permissions.PLATFORM_ROLES
    )
