"""Web 共享会话：cookie 发布 / 换令牌 / 登出。

路由形状对齐桌面旧 Stargate 客户端：

- ``POST /stargate/auth/session/cookie``（Bearer）把当前登录写成 HttpOnly cookie；
- ``POST /stargate/auth/login/session``（cookie）用共享 cookie 换一套新的 token pair；
- ``POST /stargate/auth/logout``（cookie，可选 Bearer）清除 cookie。

换令牌仍走 ``issue_session_tokens``，因此锁定/准入门禁与其它登录入口完全一致。
"""

from __future__ import annotations

import uuid
from typing import Any

import jwt
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from auth import session_meta
from auth.db.session import get_auth_session
from auth.deps import get_current_user
from auth.repository import UserRepository
from auth.service_auth import issue_session_tokens
from auth.web_session import (
    WEB_SESSION_COOKIE,
    clear_web_session_cookie,
    decode_web_session,
    set_web_session_cookie,
)
from core.contracts import CurrentUser
from core.err import BizError, CommonErr

router = APIRouter(prefix="/stargate/auth", tags=["auth-web-session"])


class WebSessionAdoptIn(BaseModel):
    """旧桌面客户端会带设备信息；当前签发表不记录设备，故仅兼容接收。"""

    device_id: str | None = None
    device_name: str | None = None
    platform: int | None = None


async def _user_or_401(db: AsyncSession, user_id: str) -> Any:
    try:
        parsed = uuid.UUID(user_id)
    except (TypeError, ValueError):
        raise BizError(CommonErr.UNAUTHORIZED, "Invalid shared session") from None
    user = await UserRepository(db).get_with_profile(parsed)
    if user is None:
        raise BizError(CommonErr.UNAUTHORIZED, "Unknown shared session")
    return user


@router.post("/session/cookie")
async def publish_web_session(
    response: Response,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> dict[str, Any]:
    """把当前 Bearer 会话发布为共享 cookie（Web 客户端登录成功后调用）。"""
    user = await _user_or_401(db, str(cur.id))
    set_web_session_cookie(response, user)
    return {"ok": True}


@router.post("/login/session")
async def adopt_web_session(
    request: Request,
    response: Response,
    info: WebSessionAdoptIn | None = None,
    db: AsyncSession = Depends(get_auth_session),
) -> dict[str, Any]:
    """用共享 cookie 换取新的 token pair（无 cookie/失效 → 401）。"""
    token = request.cookies.get(WEB_SESSION_COOKIE)
    if not token:
        raise BizError(CommonErr.UNAUTHORIZED, "No shared session")
    try:
        payload = decode_web_session(token)
    except (
        jwt.ExpiredSignatureError,
        jwt.InvalidSignatureError,
        jwt.InvalidTokenError,
        jwt.DecodeError,
    ):
        raise BizError(CommonErr.UNAUTHORIZED, "Shared session expired") from None

    user = await _user_or_401(db, str(payload.get("sub") or ""))
    version = payload.get("token_version")
    if not isinstance(version, int) or version != int(user.token_version):
        raise BizError(CommonErr.UNAUTHORIZED, "Shared session revoked")

    # 旧桌面客户端会在 body 里带设备信息；有则覆盖 UA 解析结果，没有则沿用请求头。
    request_ctx = session_meta.from_request(request)
    device = info or WebSessionAdoptIn()
    context = session_meta.build_context(
        device_id=device.device_id or request_ctx.device_id,
        device_name=device.device_name or request_ctx.device_name,
        platform=device.platform or request_ctx.platform,
        ip_address=request_ctx.ip_address,
        user_agent=request_ctx.user_agent,
        location=request_ctx.location,
    )
    access_token, refresh_token = await issue_session_tokens(
        db, user, context=context
    )
    # Sliding renewal: an active browser keeps the shared session alive.
    set_web_session_cookie(response, user)
    return {"access_token": access_token, "refresh_token": refresh_token}


@router.post("/logout")
async def clear_web_session(response: Response) -> dict[str, Any]:
    """清除共享 cookie。

    不在此处吊销 Bearer 会话：客户端登出流程先调用 ``/auth/logout``（会提升
    token_version，使已发布的共享 cookie 一并失效），这里只负责让浏览器忘掉它。
    """
    clear_web_session_cookie(response)
    return {"message": "Logged out"}
