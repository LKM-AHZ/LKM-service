"""RBAC service reads the auth verdict."""

import uuid

from app.contracts import CurrentUser
from app.modules.rbac.permissions import Permission
from app.modules.rbac.service import user_has_permission, user_permissions


def _cur(*permissions: str) -> CurrentUser:
    return CurrentUser(
        id=uuid.uuid4(),
        account_level="normal",
        role="member",
        active_roles=("normal:member",),
        permissions=permissions,
    )


async def test_user_checks_read_the_verdict_permissions() -> None:
    cur = _cur("content.create")

    assert await user_has_permission(None, cur, Permission.content_create)
    assert not await user_has_permission(None, cur, Permission.files_review)
    assert await user_permissions(None, cur) == ("content.create",)
