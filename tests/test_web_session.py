"""Web 共享会话：发布 cookie → 免登录换令牌 → 登出/吊销失效。"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.models import RefreshToken, User
from auth.web_session import WEB_SESSION_COOKIE
from tests.conftest import AuthUser, auth_user_uid


async def _user(auth_db: AsyncSession, name: str = "webuser") -> AuthUser:
    return await auth_user_uid(
        auth_db,
        username=name,
        email=f"{name}@x.test",
        nickname=name.title(),
    )


def _bearer(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


@pytest.mark.asyncio
async def test_shared_session_publish_adopt_and_logout(
    auth_db: AsyncSession, auth_front_client
) -> None:
    user = await _user(auth_db)

    # No cookie: adoption is a plain 401, not an accidental anonymous session.
    missing = await auth_front_client.post(
        "/api/v1/stargate/auth/login/session", json={}
    )
    assert missing.status_code == 401, missing.text

    published = await auth_front_client.post(
        "/api/v1/stargate/auth/session/cookie", headers=_bearer(user)
    )
    assert published.status_code == 200, published.text
    cookie = published.cookies.get(WEB_SESSION_COOKIE)
    assert cookie

    adopted = await auth_front_client.post(
        "/api/v1/stargate/auth/login/session",
        json={"device_id": "test-device", "device_name": "pytest", "platform": 1},
    )
    assert adopted.status_code == 200, adopted.text
    data = adopted.json()
    assert data["access_token"] and data["refresh_token"]

    # 换令牌时 body 里的设备信息落到会话行（Web 设备页据此聚合/命名）。
    row = await auth_db.scalar(
        select(RefreshToken)
        .where(RefreshToken.user_id == user.id)
        .order_by(RefreshToken.created_at.desc())
    )
    assert row is not None
    assert row.device_id == "test-device"
    assert row.device_name == "pytest"
    assert row.platform == 1

    me = await auth_front_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {data['access_token']}"},
    )
    assert me.status_code == 200, me.text

    out = await auth_front_client.post("/api/v1/stargate/auth/logout")
    assert out.status_code == 200
    assert WEB_SESSION_COOKIE not in auth_front_client.cookies


@pytest.mark.asyncio
async def test_shared_session_cookie_dies_with_token_version(
    auth_db: AsyncSession, auth_front_client
) -> None:
    user = await _user(auth_db, "revoked")
    published = await auth_front_client.post(
        "/api/v1/stargate/auth/session/cookie", headers=_bearer(user)
    )
    cookie = published.cookies.get(WEB_SESSION_COOKIE)
    assert cookie

    row = await auth_db.get(User, user.id)
    assert row is not None
    row.token_version += 1
    await auth_db.flush()

    adopted = await auth_front_client.post(
        "/api/v1/stargate/auth/login/session", json={}
    )
    assert adopted.status_code == 401, adopted.text
