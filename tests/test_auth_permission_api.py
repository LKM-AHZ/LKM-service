"""Internal permission endpoints: resolve, role checks, grants, import."""

import uuid

import pytest
from auth.config import settings
from auth.models import PlatformAccount, Profile, RolePermission, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import DB, Client

INTERNAL = "/api/v1/auth/internal"


@pytest.fixture
async def db(auth_db: AsyncSession) -> AsyncSession:
    """Permission tables live in the auth database."""
    return auth_db


def _headers() -> dict[str, str]:
    return {"Authorization": "Bearer internal-secret-xyz"}


@pytest.fixture(autouse=True)
def _token(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    yield
    settings.auth_http_token = ""


async def _mk_user(
    db: DB, username: str, *, account_level: str = "normal", role: str = "member"
) -> uuid.UUID:
    user = User(username=username, hashed_password="x", account_level=account_level)
    db.add(user)
    await db.flush()
    db.add(Profile(user_id=user.id, role=role))
    await db.flush()
    return user.id


async def test_permission_endpoints_require_internal_bearer(
    auth_front_client: Client,
) -> None:
    assert (await auth_front_client.get(f"{INTERNAL}/permissions")).status_code == 401
    assert (
        await auth_front_client.post(f"{INTERNAL}/authz/check-role", json={})
    ).status_code == 401
    assert (
        await auth_front_client.put(f"{INTERNAL}/role-permissions", json={})
    ).status_code == 401


async def test_resolve_covers_user_platform_unregistered_and_disabled(
    db: DB, auth_front_client: Client
) -> None:
    db.add_all(
        [
            RolePermission(
                role_name="normal:member", permission="member.comment_create"
            ),
            RolePermission(
                role_name="platform:member", permission="bot.tool.member"
            ),
            PlatformAccount(platform="discord", platform_user_id="active"),
            PlatformAccount(
                platform="discord", platform_user_id="off", status="disabled"
            ),
        ]
    )
    uid = await _mk_user(db, "resolver")
    await db.flush()

    user_body = (
        await auth_front_client.post(
            f"{INTERNAL}/authz/resolve",
            json={"principal_type": "user", "user_id": str(uid)},
            headers=_headers(),
        )
    ).json()
    assert user_body["registered"] is True
    assert user_body["permissions"] == ["member.comment_create"]

    active_body = (
        await auth_front_client.post(
            f"{INTERNAL}/authz/resolve",
            json={
                "principal_type": "platform_account",
                "platform": "discord",
                "platform_user_id": "active",
            },
            headers=_headers(),
        )
    ).json()
    assert active_body["roles"] == ["platform:member"]
    assert active_body["permissions"] == ["bot.tool.member"]

    missing_body = (
        await auth_front_client.post(
            f"{INTERNAL}/authz/resolve",
            json={
                "principal_type": "platform_account",
                "platform": "qq",
                "platform_user_id": "missing",
            },
            headers=_headers(),
        )
    ).json()
    assert missing_body["registered"] is False
    assert missing_body["roles"] == ["platform:member"]

    disabled_body = (
        await auth_front_client.post(
            f"{INTERNAL}/authz/resolve",
            json={
                "principal_type": "platform_account",
                "platform": "discord",
                "platform_user_id": "off",
            },
            headers=_headers(),
        )
    ).json()
    assert disabled_body["status"] == "disabled"
    assert disabled_body["permissions"] == []


async def test_put_role_permission_checks_actor_and_is_idempotent(
    db: DB, auth_front_client: Client
) -> None:
    plain = await _mk_user(db, "plain_actor")
    admin = await _mk_user(db, "grant_actor", account_level="admin", role="super_admin")
    db.add(
        RolePermission(
            role_name="admin:super_admin", permission="auth.permission.grant"
        )
    )
    await db.flush()

    forbidden = await auth_front_client.put(
        f"{INTERNAL}/role-permissions",
        json={
            "actor_id": str(plain),
            "role": "platform:member",
            "permission": "bot.tool.member",
            "enabled": True,
        },
        headers=_headers(),
    )
    assert forbidden.status_code == 403

    first = await auth_front_client.put(
        f"{INTERNAL}/role-permissions",
        json={
            "actor_id": str(admin),
            "role": "platform:member",
            "permission": "bot.tool.member",
            "enabled": True,
        },
        headers=_headers(),
    )
    assert first.status_code == 200
    assert first.json() == {"changed": True}

    second = await auth_front_client.put(
        f"{INTERNAL}/role-permissions",
        json={
            "actor_id": str(admin),
            "role": "platform:member",
            "permission": "bot.tool.member",
            "enabled": True,
        },
        headers=_headers(),
    )
    assert second.json() == {"changed": False}


async def test_import_is_idempotent(db, auth_front_client: Client) -> None:
    admin = await _mk_user(db, "import_actor", account_level="admin", role="super_admin")
    db.add(
        RolePermission(
            role_name="admin:super_admin", permission="auth.permission.grant"
        )
    )
    await db.flush()
    payload = {
        "actor_id": str(admin),
        "rows": [
            {
                "role_name": "platform:member",
                "permission": "bot.command.member",
                "enabled": True,
            }
        ],
    }
    first = await auth_front_client.post(
        f"{INTERNAL}/role-permissions/import", json=payload, headers=_headers()
    )
    second = await auth_front_client.post(
        f"{INTERNAL}/role-permissions/import", json=payload, headers=_headers()
    )

    assert first.json() == {"imported": 1}
    assert second.json() == {"imported": 0}


async def test_import_preserves_explicit_disabled_grant(db, auth_front_client: Client) -> None:
    admin = await _mk_user(db, "disable_actor", account_level="admin", role="super_admin")
    db.add(
        RolePermission(
            role_name="admin:super_admin", permission="auth.permission.grant"
        )
    )
    await db.flush()
    row = {
        "role_name": "admin:super_admin",
        "permission": "admin.dashboard",
        "enabled": True,
    }
    assert (
        await auth_front_client.post(
            f"{INTERNAL}/role-permissions/import",
            json={"actor_id": str(admin), "rows": [row]},
            headers=_headers(),
        )
    ).json() == {"imported": 1}

    row["enabled"] = False
    assert (
        await auth_front_client.post(
            f"{INTERNAL}/role-permissions/import",
            json={"actor_id": str(admin), "rows": [row]},
            headers=_headers(),
        )
    ).json() == {"imported": 1}

    stored = (
        await db.execute(
            select(RolePermission).where(
                RolePermission.role_name == "admin:super_admin",
                RolePermission.permission == "admin.dashboard",
            )
        )
    ).scalar_one()
    assert stored.enabled is False

    assert (
        await auth_front_client.post(
            f"{INTERNAL}/role-permissions/import",
            json={"actor_id": str(admin), "rows": [row]},
            headers=_headers(),
        )
    ).json() == {"imported": 0}


async def test_permission_catalog_is_grouped(auth_front_client: Client) -> None:
    body = (
        await auth_front_client.get(f"{INTERNAL}/permissions", headers=_headers())
    ).json()

    assert "bot.dashboard.chat" in body["namespaces"]["bot"]
    assert "auth.permission.grant" in body["namespaces"]["auth"]
