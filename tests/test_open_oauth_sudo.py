"""OAuth 授权码 + sudo 提权 + Web Connect 的闭环。"""

from __future__ import annotations

import base64
import hashlib
import hmac

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from auth.models import User
from auth.models_oauth import OAuthClient
from auth.security import create_access_token, decode_access_token
from auth.service_auth import (
    generate_refresh_token,
    hash_refresh_token,
    store_refresh_token,
)
from core.err import BizError
from core.ports import authz as authz_port
from tests.conftest import AuthUser, auth_user_uid


async def _user(auth_db: AsyncSession, name: str = "alice") -> AuthUser:
    return await auth_user_uid(auth_db, username=name, nickname=name.title())


async def _session(auth_db: AsyncSession, user_id) -> tuple[User, str]:
    """建一条带 refresh 行的真实会话，返回 (user, access_token)。"""
    user = await auth_db.get(User, user_id)
    assert user is not None
    raw = generate_refresh_token()
    await store_refresh_token(auth_db, user.id, raw)
    token = create_access_token(
        user_id=user.id,
        account_level=str(user.account_level),
        role="member",
        token_version=user.token_version,
        refresh_token_hash=hash_refresh_token(raw),
    )
    return user, token


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _pkce(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


async def _client(db: AsyncSession, *, client_id: str, secret: str | None) -> None:
    db.add(
        OAuthClient(
            client_id=client_id,
            name=f"{client_id} app",
            description="test app",
            website="https://app.example",
            redirect_uris=["lkm://auth/callback"],
            scopes=["read", "write"],
            secret=secret,
        )
    )
    await db.commit()


async def test_sudo_then_authorize_then_pkce_exchange(
    auth_app_client: AsyncClient, auth_db: AsyncSession
) -> None:
    alice = await _user(auth_db)
    _, token = await _session(auth_db, alice.id)
    await _client(auth_db, client_id="demo", secret=None)

    query = {
        "client_id": "demo",
        "redirect_uri": "lkm://auth/callback",
        "scope": "read write",
        "response_type": "code",
    }
    info = await auth_app_client.get(
        "/api/v1/auth/open/authorize", params=query, headers=_h(token)
    )
    assert info.status_code == 200, info.text
    assert info.json()["client_name"] == "demo app"
    assert info.json()["scopes"] == ["read", "write"]

    verifier = "v" * 48
    form = {
        **query,
        "authorize": "true",
        "state": "st1",
        "code_challenge": _pkce(verifier),
        "code_challenge_method": "S256",
    }
    blocked = await auth_app_client.post(
        "/api/v1/auth/open/authorize", data=form, headers=_h(token)
    )
    assert blocked.status_code == 403, blocked.text
    assert blocked.json()["code"] == "AUTH_SUDO_REQUIRED"

    started = await auth_app_client.post(
        "/api/v1/stargate/auth/sudo", headers=_h(token)
    )
    assert started.status_code == 200, started.text
    challenge = started.json()
    assert challenge["step_remain"] == 1

    factors = await auth_app_client.get(
        f"/api/v1/stargate/auth/challenge/{challenge['id']}/factors",
        headers=_h(token),
    )
    assert factors.status_code == 200
    assert [f["id"] for f in factors.json()] == ["password"]

    done = await auth_app_client.patch(
        f"/api/v1/stargate/auth/challenge/{challenge['id']}",
        json={"factor_id": "password", "password": "secret123456"},
        headers=_h(token),
    )
    assert done.status_code == 200, done.text
    assert done.json()["step_remain"] == 0

    approved = await auth_app_client.post(
        "/api/v1/auth/open/authorize", data=form, headers=_h(token)
    )
    assert approved.status_code == 200, approved.text
    redirect = approved.json()["redirectUri"]
    assert redirect.startswith("lkm://auth/callback?")
    code = redirect.split("code=")[1].split("&")[0]

    exchanged = await auth_app_client.post(
        "/api/v1/auth/open/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "lkm://auth/callback",
            "client_id": "demo",
            "code_verifier": verifier,
        },
    )
    assert exchanged.status_code == 200, exchanged.text
    body = exchanged.json()
    claims = decode_access_token(body["access_token"])
    assert claims["azp"] == "demo"
    assert claims["scope"] == "read write"

    # 刷新继承客户端与 scope 声明
    refreshed = await auth_app_client.post(
        "/api/v1/auth/refresh", json={"refresh_token": body["refresh_token"]}
    )
    assert refreshed.status_code == 200, refreshed.text
    new_claims = decode_access_token(refreshed.json()["data"]["access_token"])
    assert new_claims["azp"] == "demo"
    assert new_claims["scope"] == "read write"

    # 第三方令牌不能碰 auth 域本身（提权/改密/再授权）
    denied = await auth_app_client.post(
        "/api/v1/stargate/auth/sudo", headers=_h(body["access_token"])
    )
    assert denied.status_code == 403


async def test_connect_signature_and_session(
    auth_app_client: AsyncClient, auth_db: AsyncSession
) -> None:
    alice = await _user(auth_db)
    _, token = await _session(auth_db, alice.id)
    await _client(auth_db, client_id="webapp", secret="s3cret")

    app = await auth_app_client.get("/api/v1/develop/apps/webapp")
    assert app.status_code == 200, app.text
    payload = app.json()
    assert payload["slug"] == "webapp"
    assert payload["project"]["developer"]["publisher"] is None

    challenge = "nonce-123"
    signature = hmac.new(
        b"s3cret", challenge.encode(), hashlib.sha256
    ).hexdigest()
    checked = await auth_app_client.post(
        "/api/v1/develop/connect/webapp/validate",
        json={"challenge": challenge, "signature": signature},
        headers=_h(token),
    )
    assert checked.status_code == 200, checked.text
    assert checked.json() == {"valid": True, "secret_id": "webapp"}

    session = await auth_app_client.post(
        "/api/v1/auth/open/session",
        json={"client_id": "webapp"},
        headers=_h(token),
    )
    assert session.status_code == 200, session.text
    claims = decode_access_token(session.json()["token"])
    assert claims["azp"] == "webapp"


def test_oauth_scope_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        authz_port,
        "decode_access_token",
        lambda _token: {"azp": "demo", "scope": "read"},
    )
    authz_port.assert_oauth_method_scope("t", "GET")
    with pytest.raises(BizError):
        authz_port.assert_oauth_method_scope("t", "POST")

    monkeypatch.setattr(
        authz_port,
        "decode_access_token",
        lambda _token: {"scope": "read"},
    )
    authz_port.assert_oauth_method_scope("t", "POST")


async def test_sudo_rejects_wrong_password(
    auth_app_client: AsyncClient, auth_db: AsyncSession
) -> None:
    alice = await _user(auth_db)
    _, token = await _session(auth_db, alice.id)
    started = await auth_app_client.post(
        "/api/v1/stargate/auth/sudo", headers=_h(token)
    )
    challenge_id = started.json()["id"]
    failed = await auth_app_client.patch(
        f"/api/v1/stargate/auth/challenge/{challenge_id}",
        json={"factor_id": "password", "password": "wrong"},
        headers=_h(token),
    )
    assert failed.status_code == 401, failed.text
