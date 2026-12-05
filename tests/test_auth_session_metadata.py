"""登录请求的设备/IP/UA 元数据落到 refresh_tokens，供会话/设备页读取。"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from auth.models import RefreshToken
from auth.session_meta import (
    PLATFORM_LINUX,
    PLATFORM_WEB,
    from_request,
)
from tests.conftest import AuthUser, auth_user_uid


def _request(headers: dict[str, str]) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("203.0.113.9", 1234),
    }
    return Request(scope)


def test_from_request_parses_platform_device_and_geo() -> None:
    request = _request(
        {
            "user-agent": "Solian/0.1.1+1 (Linux; Ubuntu 24.04)",
            "x-device-id": "abc123",
            "x-real-ip": "198.51.100.4",
            "cf-ipcountry": "CN",
            "cf-ipcity": "Shanghai",
            "cf-iplatitude": "31.23",
            "cf-iplongitude": "121.47",
        }
    )
    context = from_request(request)
    assert context.device_id == "abc123"
    assert context.platform == PLATFORM_LINUX
    assert context.device_name == "Ubuntu 24.04"
    assert context.ip_address == "198.51.100.4"
    assert context.location == {
        "country_code": "CN",
        "country": None,
        "city": "Shanghai",
        "latitude": 31.23,
        "longitude": 121.47,
    }

    web = from_request(
        _request({"user-agent": "Solian/0.1.1+1 (Web; Google Inc.)"})
    )
    assert web.platform == PLATFORM_WEB
    assert web.device_name == "Web browser"


@pytest.mark.asyncio
async def test_password_login_records_request_metadata(
    auth_db: AsyncSession, auth_front_client
) -> None:
    user: AuthUser = await auth_user_uid(auth_db, username="alice")
    resp = await auth_front_client.post(
        "/api/v1/auth/login/password",
        json={"account": "alice", "password": "secret123456"},
        headers={
            "X-Device-Id": "device-a",
            "User-Agent": "Solian/0.1.1+1 (Linux; Ubuntu 24.04)",
            "X-Real-IP": "198.51.100.4",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["access_token"]

    row = await auth_db.scalar(
        select(RefreshToken).where(RefreshToken.user_id == user.id)
    )
    assert row is not None
    assert row.device_id == "device-a"
    assert row.device_name == "Ubuntu 24.04"
    assert row.platform == PLATFORM_LINUX
    assert row.ip_address == "198.51.100.4"
    assert row.user_agent.startswith("Solian/")
    assert row.last_used_at is not None
