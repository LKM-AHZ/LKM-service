"""OAuth 授权码 + 提权（sudo）+ 桌面 Connect 的服务实现。

授权码流程只服务第一方桌面作为**授权端点**、第三方应用作为**客户端**：
- 公开客户端（无 secret）必须带 PKCE（S256）；
- confidential 客户端（有 secret）在换码时校验 secret；
- 令牌带 ``azp``/``scope``，业务侧据此把第三方令牌收紧到 read/write 方法面。

提权复用 ``auth_challenges`` 表存状态，但走独立的 SDK 形状端点；完成时只更新
**发起挑战那条会话**（refresh token 哈希）的 ``sudo_until``，刷新轮换不继承。
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import secrets
import uuid
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from auth import session_meta
from auth.models import AuthChallenge, RefreshToken, User
from auth.models_oauth import OAuthAuthCode, OAuthClient, OAuthGrant
from auth.service_auth import issue_session_tokens
from core.config import settings
from core.db.base import now_iso
from core.err import BizError, CommonErr

_CODE_TTL = datetime.timedelta(minutes=settings.oauth_code_ttl_minutes)
_SUDO_TTL = datetime.timedelta(minutes=settings.oauth_sudo_ttl_minutes)
_DEVICE_PREFIX = "sudo:"


def _hash_code(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _split_scopes(raw: str | None) -> list[str]:
    return [s for s in (raw or "").split() if s]


async def get_client(db: AsyncSession, client_id: str) -> OAuthClient:
    client = await db.scalar(
        select(OAuthClient).where(
            OAuthClient.client_id == client_id, OAuthClient.active.is_(True)
        )
    )
    if client is None:
        raise BizError(CommonErr.NOT_FOUND, "unknown oauth client")
    return client


def client_info(client: OAuthClient) -> dict[str, Any]:
    """桌面 `AuthorizeClientInfo.fromJson` 的直出形状（裸 JSON）。"""
    return {
        "client_id": client.client_id,
        "client_name": client.name,
        "name": client.name,
        "description": client.description,
        "home_uri": client.website,
        "scopes": list(client.scopes),
        "picture": None,
        "background": None,
    }


def validate_redirect(client: OAuthClient, redirect_uri: str) -> None:
    if redirect_uri not in (client.redirect_uris or []):
        raise BizError(CommonErr.INVALID_INPUT, "redirect_uri is not registered")


def normalize_scopes(client: OAuthClient, requested: str | None) -> list[str]:
    wanted = _split_scopes(requested) or list(client.scopes)
    allowed = set(client.scopes)
    if any(scope not in allowed for scope in wanted):
        raise BizError(CommonErr.INVALID_INPUT, "scope is not allowed")
    return wanted


def verify_pkce(method: str | None, challenge: str | None, verifier: str) -> bool:
    if method == "S256":
        digest = hashlib.sha256(verifier.encode()).digest()
        expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        return hmac.compare_digest(expected, challenge or "")
    return hmac.compare_digest(verifier, challenge or "")


async def create_code(
    db: AsyncSession,
    *,
    client: OAuthClient,
    user_id: uuid.UUID,
    redirect_uri: str,
    scopes: list[str],
    code_challenge: str | None,
    code_challenge_method: str | None,
    parent_session_id: uuid.UUID | None = None,
) -> str:
    raw = secrets.token_urlsafe(32)
    db.add(
        OAuthAuthCode(
            code_hash=_hash_code(raw),
            client_id=client.client_id,
            user_id=user_id,
            redirect_uri=redirect_uri,
            scopes=scopes,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            parent_session_id=parent_session_id,
            expires_at=now_iso() + _CODE_TTL,
        )
    )
    await db.flush()
    return raw


async def exchange_code(
    db: AsyncSession,
    *,
    client: OAuthClient,
    raw_code: str,
    redirect_uri: str,
    code_verifier: str | None,
) -> tuple[uuid.UUID, list[str], uuid.UUID | None]:
    now = now_iso()
    row = (
        await db.execute(
            update(OAuthAuthCode)
            .where(
                OAuthAuthCode.code_hash == _hash_code(raw_code),
                OAuthAuthCode.consumed_at.is_(None),
                OAuthAuthCode.expires_at > now,
            )
            .values(consumed_at=now)
            .returning(OAuthAuthCode)
        )
    ).scalars().first()
    if row is None:
        raise BizError(CommonErr.INVALID_INPUT, "invalid or expired code")
    if row.client_id != client.client_id or row.redirect_uri != redirect_uri:
        raise BizError(CommonErr.INVALID_INPUT, "code does not match client")
    if row.code_challenge:
        if not code_verifier or not verify_pkce(
            row.code_challenge_method, row.code_challenge, code_verifier
        ):
            raise BizError(CommonErr.INVALID_INPUT, "pkce verification failed")
    elif not client.secret:
        raise BizError(CommonErr.INVALID_INPUT, "pkce required for public client")
    return row.user_id, list(row.scopes or []), row.parent_session_id


async def upsert_grant(
    db: AsyncSession, user_id: uuid.UUID, client_id: str, scopes: list[str]
) -> None:
    grant = await db.scalar(
        select(OAuthGrant).where(
            OAuthGrant.user_id == user_id, OAuthGrant.client_id == client_id
        )
    )
    if grant is None:
        db.add(OAuthGrant(user_id=user_id, client_id=client_id, scopes=scopes))
    else:
        grant.scopes = scopes
        grant.updated_at = now_iso()
    await db.flush()


async def issue_client_tokens(
    db: AsyncSession,
    user: User,
    client: OAuthClient,
    scopes: list[str],
    *,
    parent_session_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    await upsert_grant(db, user.id, client.client_id, scopes)
    access, refresh = await issue_session_tokens(
        db,
        user,
        client_id=client.client_id,
        scopes=scopes,
        # 第三方会话挂在发起授权的登录会话下；IP/UA 是 OAuth 服务端而非用户设备，
        # 因此不继承请求元数据，只用客户端名做设备名。
        context=session_meta.SessionContext(
            device_name=client.name,
            parent_id=parent_session_id,
        ),
    )
    return {
        "access_token": access,
        # 旧 Solar 客户端读 ``token``；两把都带，迁移期兼容。
        "token": access,
        "refresh_token": refresh,
        "token_type": "Bearer",
        "expires_in": settings.access_token_expire_minutes * 60,
        "refresh_expires_in": settings.refresh_token_expire_days * 86400,
        "scope": " ".join(scopes),
    }


def redirect_with(
    redirect_uri: str,
    *,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> str:
    params: dict[str, str] = {}
    if code:
        params["code"] = code
    if error:
        params["error"] = error
    if state:
        params["state"] = state
    if not params:
        return redirect_uri
    joiner = "&" if "?" in redirect_uri else "?"
    return f"{redirect_uri}{joiner}{urlencode(params)}"


# ── 提权（sudo）────────────────────────────────────────────────────────

def sdk_challenge(challenge: AuthChallenge, *, step_remain: int) -> dict[str, Any]:
    """``SnAuthChallenge.fromJson`` 的必填形状。"""
    stamp = challenge.created_at.isoformat()
    return {
        "id": str(challenge.id),
        "expired_at": challenge.expires_at.isoformat(),
        "step_remain": step_remain,
        "step_total": len(challenge.steps_done) + step_remain,
        "failed_attempts": challenge.attempts,
        "blacklist_factors": [],
        "audiences": [],
        "scopes": [],
        "ip_address": "",
        "user_agent": "",
        "account_id": str(challenge.user_id or ""),
        "created_at": stamp,
        "updated_at": stamp,
    }


def sdk_factor(factor_id: str, kind: int) -> dict[str, Any]:
    stamp = now_iso().isoformat()
    return {
        "id": factor_id,
        "type": kind,
        "created_at": stamp,
        "updated_at": stamp,
        "deleted_at": None,
        "expired_at": None,
        "enabled_at": stamp,
        "trustworthy": 1,
        "created_response": None,
    }


async def current_session(
    db: AsyncSession, token_payload: dict[str, Any]
) -> RefreshToken | None:
    rt_hash = token_payload.get("rt_hash")
    if not isinstance(rt_hash, str) or not rt_hash:
        return None
    return await db.scalar(
        select(RefreshToken).where(
            RefreshToken.token_hash == rt_hash,
            RefreshToken.revoked_at.is_(None),
        )
    )


async def session_is_elevated(
    db: AsyncSession, token_payload: dict[str, Any]
) -> bool:
    row = await current_session(db, token_payload)
    return bool(row and row.sudo_until and row.sudo_until > now_iso())


async def start_sudo_challenge(
    db: AsyncSession, user: User, token_payload: dict[str, Any]
) -> AuthChallenge:
    session = await current_session(db, token_payload)
    if session is None:
        raise BizError(CommonErr.UNAUTHORIZED, "session has no refresh token")
    challenge = AuthChallenge(
        account=user.username,
        purpose="sudo",
        session_hash=session.token_hash,
        device_hash=hashlib.sha256(
            (_DEVICE_PREFIX + session.token_hash).encode()
        ).hexdigest(),
        status="pending",
        steps_done=[],
        steps_left=["password"],
        user_id=user.id,
        expires_at=now_iso() + _SUDO_TTL,
    )
    db.add(challenge)
    await db.flush()
    return challenge


def sudo_factors(totp_enabled: bool) -> list[dict[str, Any]]:
    """可选因子：密码恒有；TOTP 已启用时追加。"""
    factors = [sdk_factor("password", 0)]
    if totp_enabled:
        factors.append(sdk_factor("totp", 1))
    return factors


async def mark_elevated(db: AsyncSession, challenge: AuthChallenge) -> None:
    now = now_iso()
    challenge.status = "complete"
    challenge.consumed = True
    challenge.steps_left = []
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.token_hash == challenge.session_hash)
        .values(sudo_until=now + _SUDO_TTL)
        .execution_options(synchronize_session=False)
    )
    await db.flush()
