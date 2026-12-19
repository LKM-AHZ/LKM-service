"""业务侧内部服务令牌守卫：bot → backend 的服务身份。
"""

from __future__ import annotations

import secrets
from typing import NoReturn

from fastapi import Header

from app.config import settings
from app.err import BizError, CommonErr
from app.secrets import reveal


def bot_service_configured() -> bool:
    """bot 服务身份是否已配置（供状态/健康自检展示，不做鉴权判定）。"""
    return bool(reveal(settings.bot_internal_token).strip())


def _deny(reason: str) -> NoReturn:
    """统一以 ``BizError`` 拒绝：所有端点走同一全局 handler 收敛到统一信封。"""
    raise BizError(CommonErr.UNAUTHORIZED, reason)


async def require_bot_service(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> None:
    """依赖：校验 ``Authorization: Bearer <LKM_BOT_INTERNAL_TOKEN>``。

    Args:
        authorization: 原始 Authorization 头，缺省为 None。

    Raises:
        BizError: 401——未配置令牌、缺头、非 Bearer、或令牌不匹配。
    """
    token = reveal(settings.bot_internal_token).strip()
    if not token:
        _deny("internal bot service is not configured")
    if not authorization:
        _deny("missing Authorization")
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(
        value.encode("utf-8"), token.encode("utf-8")
    ):
        _deny("bad internal bot token")
