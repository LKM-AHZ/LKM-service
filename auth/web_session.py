"""前台 Web 共享会话 cookie 基元（AUTH 域）。

浏览器首次登录后由 Web 客户端调用 ``POST /stargate/auth/session/cookie`` 把当前
会话写成一个 HttpOnly cookie；之后任何同域 Web 页面加载时可调用
``POST /stargate/auth/login/session`` 用该 cookie 换取一套新的 token pair，
从而「登录一次，同浏览器内多个 LKM Web 属性免登录」。

与后台 admin cookie 分开：
- 独立 cookie 名与 ``aud lkm:web`` + ``type=web_session``，前台/后台/临时 token
  互不冒用；
- ``token_version`` 编入 payload：改密或「登出全部设备」提升版本号后，旧 cookie
  即使未过期也无法再换令牌；
- cookie 只用于换令牌，本身不直接携带业务权限；接口仍走 Bearer。

*d b-less、纯函数*：签名/验签只依赖 core 与 ``auth.jwt_keys``，cookie 写入由路由
负责（需要 ``Response`` 与 ``Settings``）。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

import jwt
from fastapi import Response

from auth import jwt_keys
from core.config import settings

WEB_SESSION_COOKIE = "lkm_web_session"
WEB_SESSION_AUD = "lkm:web"
WEB_SESSION_TYPE = "web_session"
WEB_SESSION_PATH = "/"


def _domain() -> str | None:
    domain = settings.web_session_cookie_domain.strip()
    return domain or None


def _max_age() -> int:
    return max(1, int(settings.web_session_cookie_days)) * 86400


def create_web_session_token(user: Any) -> str:
    """签发共享会话 cookie 值（RS256）。

    *user* 只需暴露 ``id`` 与 ``token_version``；不绑定具体 ORM 类型。
    """
    now = datetime.datetime.now(datetime.UTC)
    issued_at = int(now.timestamp())
    payload: dict[str, object] = {
        "sub": str(user.id),
        "type": WEB_SESSION_TYPE,
        "aud": WEB_SESSION_AUD,
        "token_version": int(user.token_version),
        "jti": uuid.uuid4().hex,
        "iat": issued_at,
        "exp": issued_at + _max_age(),
    }
    return jwt_keys.encode(payload)


def decode_web_session(token: str) -> dict[str, Any]:
    """验签并校验共享会话 cookie；非法/过期抛 PyJWT 异常。"""
    payload = jwt_keys.decode(token, audience=WEB_SESSION_AUD)
    if payload.get("type") != WEB_SESSION_TYPE:
        raise jwt.InvalidTokenError("not a web session token")
    return payload


def set_web_session_cookie(response: Response, user: Any) -> None:
    response.set_cookie(
        key=WEB_SESSION_COOKIE,
        value=create_web_session_token(user),
        max_age=_max_age(),
        httponly=True,
        secure=settings.is_production,
        samesite="lax",
        path=WEB_SESSION_PATH,
        domain=_domain(),
    )


def clear_web_session_cookie(response: Response) -> None:
    response.delete_cookie(
        WEB_SESSION_COOKIE,
        path=WEB_SESSION_PATH,
        domain=_domain(),
        secure=settings.is_production,
        httponly=True,
        samesite="lax",
    )
