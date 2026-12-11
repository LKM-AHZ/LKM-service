"""Platform account management endpoints (admin-only writes)."""

import uuid

import pytest
from auth.config import settings
from auth.models import AuditLog, PlatformAccount, Profile, RolePermission, User
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import Client

INTERNAL = "/api/v1/auth/internal"


@pytest.fixture
async def db(auth_db: AsyncSession) -> AsyncSession:
    return auth_db


@pytest.fixture(autouse=True)
def _token(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    yield
    settings.auth_http_token = ""


def _headers() -> dict[str, str]:
    return {"Authorization": "Bearer internal-secret-xyz"}


async def _mk_user(
    db: AsyncSession, username: str, *, account_level: str = "normal"
) -> uuid.UUID:
    user = User(username=username, hashed_password="x", account_level=account_level)
    db.add(user)
    await db.flush()
    role = "super_admin" if account_level == "admin" else "member"
    db.add(Profile(user_id=user.id, role=role))
    await db.flush()
    return user.id


@pytest.fixture
async def actor_id(db: AsyncSession) -> uuid.UUID:
    uid = await _mk_user(db, "account_admin", account_level="admin")
    db.add(
        RolePermission(
            role_name="admin:super_admin",
            permission="platform.account.manage",
        )
    )
    await db.flush()
    return uid


async def test_create_list_patch_delete(
    db: AsyncSession, auth_front_client: Client, actor_id: uuid.UUID
) -> None:
    created = await auth_front_client.post(
        f"{INTERNAL}/platform-accounts",
        json={
            "actor_id": str(actor_id),
            "platform": "discord",
            "platform_user_id": "987654321",
            "display_name": "ops",
            "role_name": "platform:admin",
        },
        headers=_headers(),
    )
    assert created.status_code == 200
    account = created.json()
    assert account["platform"] == "discord"
    assert account["role_name"] == "platform:admin"
    assert account["status"] == "active"

    listed = await auth_front_client.get(
        f"{INTERNAL}/platform-accounts",
        params={"platform": "discord", "q": "ops"},
        headers=_headers(),
    )
    assert listed.status_code == 200
    assert listed.json()["total"] == 1

    patched = await auth_front_client.patch(
        f"{INTERNAL}/platform-accounts/{account['id']}",
        json={
            "actor_id": str(actor_id),
            "role_name": "platform:member",
            "status": "disabled",
        },
        headers=_headers(),
    )
    assert patched.status_code == 200
    assert patched.json()["role_name"] == "platform:member"
    assert patched.json()["status"] == "disabled"

    deleted = await auth_front_client.delete(
        f"{INTERNAL}/platform-accounts/{account['id']}",
        params={"actor_id": str(actor_id)},
        headers=_headers(),
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True}

    after = await auth_front_client.get(
        f"{INTERNAL}/platform-accounts", headers=_headers()
    )
    assert after.json()["total"] == 0


async def test_duplicate_identity_conflicts(
    db: AsyncSession, auth_front_client: Client, actor_id: uuid.UUID
) -> None:
    body = {
        "actor_id": str(actor_id),
        "platform": "qq",
        "platform_user_id": "10001",
    }
    first = await auth_front_client.post(
        f"{INTERNAL}/platform-accounts", json=body, headers=_headers()
    )
    second = await auth_front_client.post(
        f"{INTERNAL}/platform-accounts", json=body, headers=_headers()
    )

    assert first.status_code == 200
    assert second.status_code == 409


async def test_write_requires_manage_permission(
    db: AsyncSession, auth_front_client: Client
) -> None:
    plain = await _mk_user(db, "plain_account_actor")

    resp = await auth_front_client.post(
        f"{INTERNAL}/platform-accounts",
        json={
            "actor_id": str(plain),
            "platform": "qq",
            "platform_user_id": "20002",
        },
        headers=_headers(),
    )

    assert resp.status_code == 403


async def test_write_is_audited(
    db: AsyncSession, auth_front_client: Client, actor_id: uuid.UUID
) -> None:
    await auth_front_client.post(
        f"{INTERNAL}/platform-accounts",
        json={
            "actor_id": str(actor_id),
            "platform": "webchat",
            "platform_user_id": "alice",
        },
        headers=_headers(),
    )

    count = (
        await db.execute(
            select(func.count()).select_from(AuditLog).where(
                AuditLog.action == "platform_account.create"
            )
        )
    ).scalar_one()
    assert count == 1
