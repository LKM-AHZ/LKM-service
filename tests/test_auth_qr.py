"""扫码 / 设备码登录：新设备建会话、已登录设备批准、令牌一次性取走。"""

from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import auth_user_uid


async def test_qr_login_flow(
    auth_app_client: AsyncClient, auth_db: AsyncSession
) -> None:
    alice = await auth_user_uid(auth_db, username="alice")

    created = await auth_app_client.post(
        "/api/v1/auth/qr",
        headers={"X-Device-Id": "new-phone"},
        json={"device_name": "New Phone", "platform": 1},
    )
    assert created.status_code == 200, created.text
    data = created.json()
    qr_id = data["qr_challenge_id"]
    assert data["status"] == "pending"
    assert data["device_name"] == "New Phone"
    assert data["user_code"]

    # 未批准前轮询：无令牌
    polled = await auth_app_client.get(f"/api/v1/auth/qr/{qr_id}")
    assert polled.status_code == 200
    assert polled.json()["status"] == "pending"
    assert "access_token" not in polled.json()

    approve_headers = {"Authorization": f"Bearer {alice.token}"}
    scanned = await auth_app_client.post(
        f"/api/v1/auth/qr/{qr_id}/scan", headers=approve_headers
    )
    assert scanned.status_code == 200, scanned.text
    assert scanned.json()["status"] == "scanned"

    approved = await auth_app_client.post(
        f"/api/v1/auth/qr/{qr_id}/approve", headers=approve_headers
    )
    assert approved.status_code == 200, approved.text

    # 审批端用 status 轮询：可见 approved，但不会抢走新设备的令牌
    status = await auth_app_client.get(f"/api/v1/auth/qr/{qr_id}/status")
    assert status.status_code == 200
    assert status.json()["status"] == "approved"
    assert "access_token" not in status.json()

    # 新设备轮询一次性取走令牌
    taken = await auth_app_client.get(f"/api/v1/auth/qr/{qr_id}")
    body = taken.json()
    assert body["status"] == "approved"
    assert body["access_token"]
    assert body["refresh_token"]

    # 二次轮询不再给令牌
    again = await auth_app_client.get(f"/api/v1/auth/qr/{qr_id}")
    assert "access_token" not in again.json()


async def test_device_code_flow(
    auth_app_client: AsyncClient, auth_db: AsyncSession
) -> None:
    bob = await auth_user_uid(auth_db, username="bob")

    created = await auth_app_client.post(
        "/api/v1/auth/qr",
        headers={"X-Device-Id": "tv"},
        json={"device_name": "TV", "platform": 2},
    )
    code = created.json()["user_code"]

    pending = await auth_app_client.get(f"/api/v1/auth/qr/device-code/{code}")
    assert pending.status_code == 200
    assert pending.json()["status"] == "pending"

    approved = await auth_app_client.post(
        f"/api/v1/auth/qr/device-code/{code}/approve",
        headers={"Authorization": f"Bearer {bob.token}"},
    )
    assert approved.status_code == 200, approved.text

    status = await auth_app_client.get(
        f"/api/v1/auth/qr/device-code/{code}/status"
    )
    assert status.json()["status"] == "approved"
    assert "access_token" not in status.json()

    taken = await auth_app_client.get(f"/api/v1/auth/qr/device-code/{code}")
    assert taken.json()["access_token"]


async def test_declined_qr_never_issues_token(
    auth_app_client: AsyncClient, auth_db: AsyncSession
) -> None:
    alice = await auth_user_uid(auth_db, username="alice")
    created = await auth_app_client.post(
        "/api/v1/auth/qr",
        headers={"X-Device-Id": "laptop"},
        json={"device_name": "Laptop", "platform": 0},
    )
    qr_id = created.json()["qr_challenge_id"]
    declined = await auth_app_client.post(
        f"/api/v1/auth/qr/{qr_id}/decline",
        headers={"Authorization": f"Bearer {alice.token}"},
    )
    assert declined.status_code == 200
    polled = await auth_app_client.get(f"/api/v1/auth/qr/{qr_id}")
    assert polled.json()["status"] == "declined"
    assert "access_token" not in polled.json()
