"""账户安全偏好落库、已授权应用真实读写、会话字段映射。"""

from __future__ import annotations

import datetime
import secrets
import uuid

import pytest
from auth.models import RefreshToken
from auth.models_oauth import OAuthClient, OAuthGrant
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import DB, AuthUser, Client, auth_user_uid


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


async def _user(auth_db: AsyncSession, name: str = "alice") -> AuthUser:
    return await auth_user_uid(auth_db, username=name, nickname=name.title())


async def _grant(
    auth_db: AsyncSession,
    user_id,
    *,
    client_id: str = "demo",
    picture_id: uuid.UUID | None = None,
) -> None:
    auth_db.add(
        OAuthClient(
            client_id=client_id,
            name="Demo App",
            description="demo description",
            picture_id=picture_id,
            redirect_uris=["lkm://auth/callback"],
            scopes=["read", "write"],
        )
    )
    auth_db.add(OAuthGrant(user_id=user_id, client_id=client_id, scopes=["read"]))
    await auth_db.flush()


async def _refresh(
    auth_db: AsyncSession,
    user_id,
    *,
    client_id: str | None,
    scopes: list[str] | None,
    kind: str = "app",
) -> RefreshToken:
    row = RefreshToken(
        user_id=user_id,
        token_hash=secrets.token_hex(32),
        kind=kind,
        client_id=client_id,
        scopes=scopes,
        active_roles=["member"],
        expires_at=datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=7),
    )
    auth_db.add(row)
    await auth_db.flush()
    return row


@pytest.mark.asyncio
async def test_security_preferences_roundtrip(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db)

    got = await client.get("/api/v1/stargate/security/preferences", headers=_h(alice))
    assert got.status_code == 200, got.text
    assert got.json() == {"mode": "default"}

    patched = await client.patch(
        "/api/v1/stargate/security/preferences",
        json={"mode": "lockdown"},
        headers=_h(alice),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json() == {"mode": "lockdown"}

    again = await client.get("/api/v1/stargate/security/preferences", headers=_h(alice))
    assert again.json() == {"mode": "lockdown"}

    bad = await client.patch(
        "/api/v1/stargate/security/preferences",
        json={"mode": "nonsense"},
        headers=_h(alice),
    )
    assert bad.status_code == 422, bad.text


@pytest.mark.asyncio
async def test_authorized_apps_read_update_revoke(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db)
    await _grant(auth_db, alice.id)

    listed = await client.get("/api/v1/stargate/authorized-apps", headers=_h(alice))
    assert listed.status_code == 200, listed.text
    assert listed.headers["x-total"] == "1"
    [app] = listed.json()
    assert app["id"] == "demo"
    assert app["app_id"] == "demo"
    assert app["name"] == "Demo App"
    assert app["description"] == "demo description"
    assert app["picture"] is None
    assert app["scopes"] == ["read"]
    assert app["created_at"] and app["updated_at"]

    updated = await client.post(
        "/api/v1/stargate/authorized-apps/demo/scopes",
        json={"scopes": ["read", "write"]},
        headers=_h(alice),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json() == {"id": "demo", "scopes": ["read", "write"]}

    relisted = await client.get("/api/v1/stargate/authorized-apps", headers=_h(alice))
    assert relisted.json()[0]["scopes"] == ["read", "write"]

    revoked = await client.delete(
        "/api/v1/stargate/authorized-apps/demo", headers=_h(alice)
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json() == {"revoked": True}

    empty = await client.get("/api/v1/stargate/authorized-apps", headers=_h(alice))
    assert empty.headers["x-total"] == "0"
    assert empty.json() == []


@pytest.mark.asyncio
async def test_authorized_app_picture_reference(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db)
    file_id = uuid.uuid4()
    await _grant(auth_db, alice.id, picture_id=file_id)

    listed = await client.get(
        "/api/v1/stargate/authorized-apps", headers=_h(alice)
    )
    assert listed.json()[0]["picture"] == {"id": str(file_id)}


@pytest.mark.asyncio
async def test_authorized_apps_scope_validation_and_missing(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db)
    await _grant(auth_db, alice.id)

    bad = await client.post(
        "/api/v1/stargate/authorized-apps/demo/scopes",
        json={"scopes": "read"},
        headers=_h(alice),
    )
    assert bad.status_code == 422, bad.text

    missing = await client.post(
        "/api/v1/stargate/authorized-apps/nope/scopes",
        json={"scopes": ["read"]},
        headers=_h(alice),
    )
    assert missing.status_code == 404, missing.text


@pytest.mark.asyncio
async def test_sessions_and_devices_map_refresh_token_columns(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db)
    row = await _refresh(
        auth_db, alice.id, client_id="webapp", scopes=["read", "write"]
    )

    sessions = await client.get("/api/v1/stargate/sessions", headers=_h(alice))
    assert sessions.status_code == 200, sessions.text
    [session] = sessions.json()
    assert session["id"] == str(row.id)
    assert session["scopes"] == ["read", "write"]
    assert session["audiences"] == ["member"]
    assert session["type"] == 1
    assert session["category"] == "device"
    assert session["is_current"] is False
    # 未携带请求元数据的旧行保持 null 而非编造
    assert session["ip_address"] is None
    assert session["user_agent"] is None
    assert session["location"] is None
    assert session["children_count"] == 0

    devices = await client.get("/api/v1/stargate/devices", headers=_h(alice))
    assert devices.status_code == 200, devices.text
    [device] = devices.json()
    assert device["device_id"] == str(row.id)
    assert device["category"] == "device"
    assert device["sessions"][0]["id"] == str(row.id)
