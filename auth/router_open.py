"""OAuth 第三方授权（授权码 + PKCE）与桌面 Connect 会话签发。

裸 JSON（不是 ApiResp 信封）：桌面授权页与外部 OAuth 客户端都按旧 Solar 形状直读。
授权批准要求当前会话已 step-up 提权，未提权返回 403 ``AUTH_SUDO_REQUIRED`` 触发
桌面共享提权流程。
"""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Depends, Form
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from auth import service_open
from auth.db.session import get_auth_session
from auth.deps import _parse_bearer, get_current_user, parse_access_claims
from auth.models import User
from core.contracts import CurrentUser
from core.err import BizError, CommonErr

router = APIRouter(prefix="/auth/open", tags=["auth-open"])


def sudo_required_response() -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content={
            "code": "AUTH_SUDO_REQUIRED",
            "message": "Elevation required",
            "data": None,
        },
    )


async def _require_sudo(db: AsyncSession, token: str) -> JSONResponse | None:
    _, payload, _ = parse_access_claims(token)
    if not await service_open.session_is_elevated(db, dict(payload)):
        return sudo_required_response()
    return None


@router.get("/authorize")
async def authorize_info(
    client_id: str,
    redirect_uri: str,
    scope: str | None = None,
    response_type: str = "code",
    code_challenge: str | None = None,
    code_challenge_method: str | None = None,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> dict[str, Any]:
    """授权页首帧：客户端身份与请求 scope。"""
    del code_challenge, code_challenge_method
    if response_type != "code":
        raise BizError(CommonErr.INVALID_INPUT, "unsupported response_type")
    client = await service_open.get_client(db, client_id)
    service_open.validate_redirect(client, redirect_uri)
    service_open.normalize_scopes(client, scope)
    return service_open.client_info(client)


@router.post("/authorize")
async def authorize_decision(
    client_id: str = Form(...),
    redirect_uri: str = Form(...),
    authorize: bool = Form(...),
    scope: str | None = Form(None),
    state: str | None = Form(None),
    response_type: str = Form("code"),
    code_challenge: str | None = Form(None),
    code_challenge_method: str | None = Form(None),
    cur: CurrentUser = Depends(get_current_user),
    token: str = Depends(_parse_bearer),
    db: AsyncSession = Depends(get_auth_session),
) -> Any:
    """同意/拒绝授权。同意需提权；拒绝直接带 ``error`` 回跳。"""
    if response_type != "code":
        raise BizError(CommonErr.INVALID_INPUT, "unsupported response_type")
    client = await service_open.get_client(db, client_id)
    service_open.validate_redirect(client, redirect_uri)
    if not authorize:
        return {
            "redirectUri": service_open.redirect_with(
                redirect_uri, state=state, error="access_denied"
            )
        }

    blocked = await _require_sudo(db, token)
    if blocked is not None:
        return blocked

    scopes = service_open.normalize_scopes(client, scope)
    if not client.secret and not code_challenge:
        raise BizError(CommonErr.INVALID_INPUT, "pkce required for public client")
    # 发起授权的登录会话：换码后签发的第三方会话作为它的子会话出现在设备/会话树上。
    _, payload, _ = parse_access_claims(token)
    parent = await service_open.current_session(db, dict(payload))
    code = await service_open.create_code(
        db,
        client=client,
        user_id=cur.id,
        redirect_uri=redirect_uri,
        scopes=scopes,
        code_challenge=code_challenge,
        code_challenge_method=code_challenge_method,
        parent_session_id=parent.id if parent is not None else None,
    )
    await service_open.upsert_grant(db, cur.id, client.client_id, scopes)
    return {
        "redirectUri": service_open.redirect_with(
            redirect_uri, code=code, state=state
        )
    }


@router.post("/token")
async def token_exchange(
    grant_type: str = Form(...),
    code: str = Form(...),
    redirect_uri: str = Form(...),
    client_id: str = Form(...),
    code_verifier: str | None = Form(None),
    client_secret: str | None = Form(None),
    db: AsyncSession = Depends(get_auth_session),
) -> dict[str, Any]:
    """授权码换热：PKCE / confidential secret 二选一。"""
    if grant_type != "authorization_code":
        raise BizError(CommonErr.INVALID_INPUT, "unsupported grant_type")
    client = await service_open.get_client(db, client_id)
    if client.secret and (
        not client_secret or not hmac.compare_digest(client.secret, client_secret)
    ):
        raise BizError(CommonErr.FORBIDDEN, "invalid client secret")
    user_id, scopes, parent_session_id = await service_open.exchange_code(
        db,
        client=client,
        raw_code=code,
        redirect_uri=redirect_uri,
        code_verifier=code_verifier,
    )
    user = await db.get(User, user_id)
    if user is None:
        raise BizError(CommonErr.UNAUTHORIZED, "user not found")
    return await service_open.issue_client_tokens(
        db,
        user,
        client,
        scopes,
        parent_session_id=parent_session_id,
    )


class ConnectSessionIn(BaseModel):
    client_id: str


@router.post("/session")
async def connect_session(
    payload: ConnectSessionIn,
    cur: CurrentUser = Depends(get_current_user),
    token: str = Depends(_parse_bearer),
    db: AsyncSession = Depends(get_auth_session),
) -> dict[str, Any]:
    """桌面 Web Connect：应用签名已在本地校验，这里为用户签发绑定客户端的令牌。"""
    client = await service_open.get_client(db, payload.client_id)
    user = await db.get(User, cur.id)
    if user is None:
        raise BizError(CommonErr.UNAUTHORIZED, "user not found")
    _, claims, _ = parse_access_claims(token)
    parent = await service_open.current_session(db, dict(claims))
    return await service_open.issue_client_tokens(
        db,
        user,
        client,
        list(client.scopes),
        parent_session_id=parent.id if parent is not None else None,
    )
