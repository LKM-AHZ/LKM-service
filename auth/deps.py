"""FastAPI 路由的 JWT 依赖注入。"""

import contextlib
import datetime as _dt
import logging
import uuid
from collections.abc import Mapping
from typing import Any

from fastapi import Depends, Header
from jwt import PyJWTError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from auth.account_state import lock_is_active
from auth.admission import admission_is_active
from auth.db.session import get_auth_session
from auth.errors import AuthErr
from auth.models import User
from auth.providers.base import EmailProvider, SmsProvider
from auth.providers.console import ConsoleEmailProvider, ConsoleSmsProvider
from auth.repository import UserRoleRepository
from auth.security import decode_access_token
from auth.service_authz import (
    CAUSE_LOCKED,
    CAUSE_NOT_ADMIN,
    CAUSE_NOT_FOUND,
    CAUSE_PASSWORD_CHANGED,
    CAUSE_SESSION_REVOKED,
)
from auth.token_revocation import is_jti_blocked, token_version_is_stale
from core.config import is_test_env
from core.contracts import CurrentUser
from core.err import BizError, CommonErr
from core.ports.authz import _bearer_token, _parse_bearer, assert_mfa_trusted
from core.rbac_roles import (
    SSD_CONSTRAINTS,
    activated_roles,
    authorized_roles,
    satisfies_constraints,
    session_roles_claim,
)

logger = logging.getLogger(__name__)


def parse_access_claims(
    token: str,
) -> tuple[uuid.UUID, Mapping[str, Any], tuple[str, ...] | None]:
    """解签并校验访问令牌的基础载荷（不查库）。任何失败抛 ``BizError``。

    两条 realm 共用：auth 进程本地裁决（本模块）与 app realm 的 HTTP 缝实现
    （``auth.ports_impl``），避免各自复制用户 id / 角色声明的解析。
    """
    try:
        payload = decode_access_token(token)
    except (PyJWTError, ValueError) as exc:
        raise BizError(AuthErr.TOKEN_INVALID) from exc
    try:
        selected_roles = session_roles_claim(payload.get("active_roles"))
    except ValueError as exc:
        raise BizError(AuthErr.TOKEN_INVALID) from exc

    raw_user_id = payload.get("user_id")
    if not raw_user_id:
        raise BizError(AuthErr.TOKEN_INVALID, "Token missing user_id")
    try:
        user_id = uuid.UUID(str(raw_user_id))
    except ValueError as exc:
        raise BizError(AuthErr.TOKEN_INVALID, "Token user_id malformed") from exc
    return user_id, payload, selected_roles


async def _resolve_current_user(token: str, db: AsyncSession) -> CurrentUser:
    """解码令牌并在 auth 库查找用户（auth 进程本地裁决）。任何失败都抛 ``BizError``。"""
    user_id, payload, selected_roles = parse_access_claims(token)

    if await is_jti_blocked(payload.get("jti")):
        raise BizError(
            AuthErr.TOKEN_EXPIRED, "Session invalidated – please login again"
        )

    if await token_version_is_stale(user_id, payload.get("token_version")):
        raise BizError(
            AuthErr.TOKEN_EXPIRED, "Session invalidated – please login again"
        )

    result = await db.execute(
        select(User).where(User.id == user_id).options(selectinload(User.profile))
    )
    user = result.scalars().first()
    if user is None:
        raise BizError(AuthErr.USER_NOT_FOUND)

    # 检查账号是否被锁定（判据统一在 auth.account_state：永久锁 locked_until=NULL 也算锁定）
    if lock_is_active(user):
        raise BizError(AuthErr.ACCOUNT_LOCKED)
    # 准入非 active（待审/被拒）的既有 token 一并失效：审核拒绝时已 bump token_version，
    # 这里兜住「状态变更但版本未及更新」的窗口；错误码复用 ACCOUNT_LOCKED 不额外泄露状态。
    if not admission_is_active(user):
        raise BizError(AuthErr.ACCOUNT_LOCKED)

    # token_version 检查：如果用户的 token_version 已经被提升（例如注销或密码重置后），令牌无效。
    token_ver = payload.get("token_version")
    if token_ver is not None and token_ver != user.token_version:
        raise BizError(
            AuthErr.TOKEN_EXPIRED, "Session invalidated – please login again"
        )

    if user.updated_at:
        token_iat = payload.get("iat")
        if token_iat is not None:
            updated: _dt.datetime = user.updated_at
            token_time = _dt.datetime.fromtimestamp(float(token_iat), tz=_dt.UTC)
            if updated - token_time > _dt.timedelta(seconds=5):
                raise BizError(
                    AuthErr.TOKEN_EXPIRED, "Password changed – please login again"
                )

    profile = user.profile
    role: str = profile.role if profile else "member"
    assigned = await UserRoleRepository(db).list_roles(user.id)
    try:
        if not satisfies_constraints(
            authorized_roles(str(user.account_level), role, assigned), SSD_CONSTRAINTS
        ):
            raise ValueError("Assigned roles violate SSD")
        active = activated_roles(
            str(user.account_level),
            role,
            assigned,
            selected_roles,
        )
    except ValueError as exc:
        raise BizError(AuthErr.TOKEN_INVALID) from exc
    return CurrentUser(
        id=user.id,
        account_level=str(user.account_level),
        role=role,
        active_roles=active,
        email=user.email,
        phone=user.phone,
        has_verified_contact=bool(user.email or user.phone),
        activated_at=user.activated_at,
    )


def _fail_current_user(cause: object | None) -> BizError:
    """把 seam 返回的 cause 映射成与本地路径一致的单点失败 BizError（fail-closed 拒）。"""
    if cause == CAUSE_LOCKED:
        return BizError(AuthErr.ACCOUNT_LOCKED)
    if cause == CAUSE_SESSION_REVOKED:
        return BizError(
            AuthErr.TOKEN_EXPIRED, "Session invalidated – please login again"
        )
    if cause == CAUSE_PASSWORD_CHANGED:
        return BizError(AuthErr.TOKEN_EXPIRED, "Password changed – please login again")
    if cause == CAUSE_NOT_FOUND:
        return BizError(AuthErr.USER_NOT_FOUND)
    if cause == CAUSE_NOT_ADMIN:
        return BizError(CommonErr.FORBIDDEN, "Insufficient permission")
    return BizError(AuthErr.TOKEN_INVALID, "Account state cannot be proven")


async def _resolve_via_seam(
    user_id: uuid.UUID,
    expect_token_version: int,
    iat_ts: object,
    *,
    require_admin: bool,
    jti: str | None = None,
    selected_roles: tuple[str, ...] | None = None,
) -> CurrentUser:
    """经 auth internal authz 裁决一次会话并重建 CurrentUser。

    任何网络/5xx/畸形由 seam 抛 ``UserHttpUnavailable``（fail-closed）：此缝拿不到裁决
    必然判 403/401，绝不“连不上就放行”。返回的 role/account_level 用 auth 权威值。
    """
    from auth import user_http as auth_user_http

    # 规范化“非数值/畸形”的 iat 载荷为一可比较 float；缺失 → None（不检查改密撤销）。
    iat_secs: float | None = None
    if isinstance(iat_ts, (int, float)):
        iat_secs = float(iat_ts)
    elif isinstance(iat_ts, str):
        try:
            iat_secs = float(iat_ts)
        except ValueError:
            iat_secs = None

    try:
        kwargs = (
            {"selected_roles": selected_roles} if selected_roles is not None else {}
        )
        verdict = await auth_user_http.authorize_via_seam(
            user_id=user_id,
            expect_token_version=expect_token_version,
            iat_ts=iat_secs,
            require_admin=require_admin,
            jti=jti,
            **kwargs,
        )
    except auth_user_http.UserHttpUnavailable as exc:
        raise BizError(
            AuthErr.TOKEN_INVALID, "Account state service unavailable"
        ) from exc

    if not verdict.get("ok"):
        raise _fail_current_user(verdict.get("cause"))
    active_roles = verdict.get("active_roles")
    if not isinstance(active_roles, (list, tuple)) or any(
        not isinstance(role, str) for role in active_roles
    ):
        raise BizError(AuthErr.TOKEN_INVALID, "Account roles cannot be proven")
    if selected_roles is not None and (
        len(active_roles) != len(set(active_roles))
        or set(active_roles) != set(selected_roles)
    ):
        raise BizError(AuthErr.TOKEN_INVALID, "Session roles cannot be proven")
    activated_raw = verdict.get("activated_at")
    activated_at = None
    if isinstance(activated_raw, str):
        with contextlib.suppress(ValueError):
            activated_at = _dt.datetime.fromisoformat(activated_raw)
    return CurrentUser(
        id=user_id,
        account_level=str(verdict.get("account_level") or ""),
        role=str(verdict.get("role") or "member"),
        active_roles=tuple(active_roles),
        email=None,
        phone=None,
        has_verified_contact=bool(verdict.get("has_verified_contact")),
        activated_at=activated_at,
    )


def _reject_oauth_token(token: str) -> None:
    """第三方令牌不得操作 auth 域本身（改密/设备批准/授权他人）。

    ``azp`` 令牌只给业务 API 用；auth 进程的依赖面直接拒绝，避免 token 自我提权。
    """
    _, payload, _ = parse_access_claims(token)
    if payload.get("azp"):
        raise BizError(CommonErr.FORBIDDEN, "oauth token cannot access auth endpoints")


async def get_current_user(
    token: str = Depends(_parse_bearer),
    db: AsyncSession = Depends(get_auth_session),
) -> CurrentUser:
    """必选 JWT 认证依赖。抛出ERROR"""
    _reject_oauth_token(token)
    return await _resolve_current_user(token, db)


async def get_optional_user(
    authorization: str | None = Header(None, alias="Authorization"),
    db: AsyncSession = Depends(get_auth_session),
) -> CurrentUser | None:
    """可选 JWT 认证依赖。不抛出ERROR"""
    token = _bearer_token(authorization)
    if token is None:
        return None
    try:
        _reject_oauth_token(token)
        return await _resolve_current_user(token, db)
    except (BizError, PyJWTError) as exc:
        logger.debug("optional auth ignored: %s", exc)
        return None


async def get_current_user_2fa(
    token: str = Depends(_parse_bearer),
    cur: CurrentUser = Depends(get_current_user),
) -> CurrentUser:
    """前台危险操作依赖：在有效会话之上，另要求本会话已通过 step-up 2FA 且信任未过期（1 小时）。

    校验失败抛 CommonErr.MFA_REQUIRED，前端据此弹 TOTP 验证（POST /auth/2fa/step-up）后重试。
    未启用 TOTP 的用户同样无法满足 mfa 标记，一并引导先启用 2FA（与后台 require_admin_2fa 行为一致）。
    """
    assert_mfa_trusted(token)
    return cur


require_2fa = Depends(get_current_user_2fa)


def get_sms_provider() -> SmsProvider:
    """返回已配置的短信服务提供商。

    仓库里目前**只有**测试用的 ConsoleSmsProvider（把脱敏验证码写日志），没有任何真实网关
    实现，也没有读取 ``LKM_SMS_PROVIDER`` 的装配代码（该名字此前只出现在下面的报错文本里）。
    故非测试环境一律 fail-closed：绝不退回 console（那等于把验证码写进生产日志）。
    """
    if is_test_env():
        return ConsoleSmsProvider()
    raise RuntimeError(
        "No SMS provider available: only the test-only ConsoleSmsProvider is implemented and "
        "no real gateway is wired (nothing reads LKM_SMS_PROVIDER). "
        "Implement/register one under auth/providers/ before enabling SMS flows."
    )


def require_device_id(
    x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
) -> str:
    """挑战流程的设备标识（``X-Device-Id`` 请求头）。

    统一走请求头而不是 body/query：建挑战、提因子、读状态、发码、作废五个端点
    plus passkey 的 start/complete 都要它，散在 body 与 query 两种形状里，客户端
    每加一个端点就得再赌一次绑定位置（写错不会报参数错误，只会得到「挑战不存在」）。
    """
    value = (x_device_id or "").strip()
    if not value:
        raise BizError(CommonErr.INVALID_INPUT, "X-Device-Id header required")
    if len(value) > 128:
        raise BizError(CommonErr.INVALID_INPUT, "X-Device-Id header too long")
    return value


def get_email_provider() -> EmailProvider:
    """返回已配置的邮件服务提供商。

    与 :func:`get_sms_provider` 同：只有测试用 ConsoleEmailProvider，非测试环境 fail-closed，
    报错文本不再指向一个无人读取的环境变量。
    """
    if is_test_env():
        return ConsoleEmailProvider()
    raise RuntimeError(
        "No Email provider available: only the test-only ConsoleEmailProvider is implemented "
        "and no real mail gateway is wired (nothing reads LKM_EMAIL_PROVIDER). "
        "Implement/register one under auth/providers/ before enabling email flows."
    )
