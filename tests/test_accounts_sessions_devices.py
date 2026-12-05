"""设备/会话页：真实设备元数据、聚合、重命名、子会话与「保留当前」撤销。"""

from __future__ import annotations

import datetime
import secrets

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from auth.models import RefreshToken
from auth.security import create_access_token
from tests.conftest import DB, AuthUser, Client, auth_user_uid


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _user(auth_db: AsyncSession) -> AuthUser:
    return await auth_user_uid(auth_db, username="alice", nickname="Alice")


def _refresh(
    auth_db: AsyncSession,
    user_id,
    *,
    device_id: str | None = None,
    device_name: str | None = None,
    platform: int = 0,
    label: str | None = None,
    parent_id=None,
    client_id: str | None = None,
    last_used_at: datetime.datetime | None = None,
) -> RefreshToken:
    row = RefreshToken(
        user_id=user_id,
        token_hash=secrets.token_hex(32),
        kind="web",
        client_id=client_id,
        active_roles=["member"],
        device_id=device_id,
        device_name=device_name,
        platform=platform,
        label=label,
        ip_address="203.0.113.7",
        user_agent="Solian/0.1.1+1 (Linux; Ubuntu 24.04)",
        location={"city": "Shanghai", "country_code": "CN"},
        trusted=True,
        parent_id=parent_id,
        last_used_at=last_used_at or datetime.datetime.now(datetime.UTC),
        expires_at=datetime.datetime.now(datetime.UTC)
        + datetime.timedelta(days=7),
    )
    auth_db.add(row)
    return row


def _token(user: AuthUser, rt_hash: str | None = None) -> str:
    return create_access_token(
        user_id=user.id,
        account_level=user.account_level,
        role="member",
        token_version=0,
        refresh_token_hash=rt_hash,
    )


@pytest.mark.asyncio
async def test_devices_group_by_device_and_expose_metadata(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db)
    current = _refresh(
        auth_db,
        alice.id,
        device_id="device-a",
        device_name="Ubuntu",
        platform=6,
        label="工作机",
    )
    rotated = _refresh(
        auth_db,
        alice.id,
        device_id="device-a",
        device_name="Ubuntu",
        platform=6,
        label="工作机",
    )
    _refresh(
        auth_db,
        alice.id,
        device_id="device-b",
        device_name="Windows",
        platform=5,
        last_used_at=datetime.datetime.now(datetime.UTC)
        - datetime.timedelta(minutes=30),
    )
    await auth_db.flush()
    token = _token(alice, current.token_hash)

    resp = await client.get("/api/v1/stargate/devices", headers=_h(token))
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-total"] == "2"
    first, second = resp.json()
    assert first["device_id"] == "device-a"
    assert first["device_name"] == "Ubuntu"
    assert first["device_label"] == "工作机"
    assert first["platform"] == 6
    assert first["is_current"] is True
    assert first["is_online"] is True
    assert {s["id"] for s in first["sessions"]} == {
        str(current.id),
        str(rotated.id),
    }
    current_session = next(
        s for s in first["sessions"] if s["id"] == str(current.id)
    )
    assert current_session["is_current"] is True
    assert current_session["ip_address"] == "203.0.113.7"
    assert current_session["user_agent"].startswith("Solian/")
    assert current_session["location"]["city"] == "Shanghai"
    assert current_session["trusted"] is True
    assert current_session["category"] == "device"

    assert second["device_id"] == "device-b"
    assert second["is_current"] is False
    assert second["sessions"][0]["is_online"] is False


@pytest.mark.asyncio
async def test_device_rename_and_revoke(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db)
    _refresh(auth_db, alice.id, device_id="device-a", device_name="Ubuntu")
    other = _refresh(auth_db, alice.id, device_id="device-b", device_name="Windows")
    await auth_db.flush()

    renamed = await client.patch(
        "/api/v1/stargate/devices/device-a/label",
        json="书房主机",
        headers=_h(alice.token),
    )
    assert renamed.status_code == 200, renamed.text
    listed = await client.get("/api/v1/stargate/devices", headers=_h(alice.token))
    labels = {d["device_id"]: d["device_label"] for d in listed.json()}
    assert labels["device-a"] == "书房主机"

    revoked = await client.delete(
        "/api/v1/stargate/devices/device-b", headers=_h(alice.token)
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked"] == 1
    await auth_db.refresh(other)
    assert other.revoked_at is not None

    missing = await client.patch(
        "/api/v1/stargate/devices/nope/label",
        json="x",
        headers=_h(alice.token),
    )
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_session_children_and_type_filter(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db)
    parent = _refresh(auth_db, alice.id, device_id="device-a", device_name="Ubuntu")
    await auth_db.flush()
    child = _refresh(
        auth_db,
        alice.id,
        device_id="device-a",
        device_name="Demo App",
        client_id="demo",
        parent_id=parent.id,
    )
    await auth_db.flush()

    roots = await client.get(
        "/api/v1/stargate/sessions",
        params={"includeChildren": "false"},
        headers=_h(alice.token),
    )
    assert roots.status_code == 200, roots.text
    [root] = roots.json()
    assert root["id"] == str(parent.id)
    assert root["children_count"] == 1

    children = await client.get(
        f"/api/v1/stargate/sessions/{parent.id}/children",
        headers=_h(alice.token),
    )
    assert children.status_code == 200, children.text
    assert children.headers["x-total"] == "1"
    [kid] = children.json()
    assert kid["id"] == str(child.id)
    assert kid["type"] == 1
    assert kid["parent_id"] == str(parent.id)

    # 显式类型过滤是搜索：子会话也应命中 OAuth。
    oauth = await client.get(
        "/api/v1/stargate/sessions",
        params={"type": 1},
        headers=_h(alice.token),
    )
    assert oauth.status_code == 200, oauth.text
    assert [row["id"] for row in oauth.json()] == [str(child.id)]

    # 子会话不是独立设备：设备页只看到父会话所在的那一台。
    devices = await client.get("/api/v1/stargate/devices", headers=_h(alice.token))
    assert devices.headers["x-total"] == "1"
    assert len(devices.json()[0]["sessions"]) == 1


@pytest.mark.asyncio
async def test_revoke_other_sessions_keeps_current(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db)
    current = _refresh(auth_db, alice.id, device_id="device-a")
    other = _refresh(auth_db, alice.id, device_id="device-b")
    await auth_db.flush()

    resp = await client.delete(
        "/api/v1/stargate/sessions/other",
        headers=_h(_token(alice, current.token_hash)),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["revoked"] == 1
    await auth_db.refresh(current)
    await auth_db.refresh(other)
    assert current.revoked_at is None
    assert other.revoked_at is not None


@pytest.mark.asyncio
async def test_revoke_other_devices_keeps_current_device(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db)
    current = _refresh(auth_db, alice.id, device_id="device-a")
    same_device = _refresh(auth_db, alice.id, device_id="device-a")
    other = _refresh(auth_db, alice.id, device_id="device-b")
    await auth_db.flush()

    resp = await client.delete(
        "/api/v1/stargate/devices/other",
        headers=_h(_token(alice, current.token_hash)),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["revoked"] == 1
    for row in (current, same_device):
        await auth_db.refresh(row)
        assert row.revoked_at is None
    await auth_db.refresh(other)
    assert other.revoked_at is not None
