"""service 侧 access token 声明解析与 ``CurrentUser`` 重建。

**跨仓库只走网络**：本模块只做「本地解签 + 解析声明」（持公钥，无需跨网），
真正的账户状态裁决一律经 HTTP 缝由 auth 权威给出（见
:mod:`app.ports_http.ports_impl`）。

与 auth 侧 ``auth/deps.py`` 的 ``parse_access_claims`` / ``_resolve_via_seam`` 语义
逐字对齐——两侧对同一 token 必须得出同一结论，否则会出现「auth 放行、service 拒」
或反之的认证语义分裂。
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import uuid
from collections.abc import Mapping
from typing import Any

from jwt import PyJWTError

from app.contracts import CurrentUser
from app.err import AuthErr, BizError, CommonErr
from app.ports_http.jwt_verify import decode_access_token
from app.rbac_roles import session_roles_claim

# ── auth 侧 ``/auth/internal/authz`` 的 cause 枚举（必须逐字同值） ──
CAUSE_LOCKED = "locked"
CAUSE_SESSION_REVOKED = "session_revoked"
CAUSE_PASSWORD_CHANGED = "password_changed"
CAUSE_NOT_FOUND = "not_found"
CAUSE_NOT_ADMIN = "not_admin"


def parse_access_claims(
    token: str,
) -> tuple[uuid.UUID, Mapping[str, Any], tuple[str, ...] | None]:
    """解签并校验访问令牌的基础载荷（**不查库、不跨网**）。任何失败抛 ``BizError``。"""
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


def fail_current_user(cause: object | None) -> BizError:
    """把缝返回的 cause 映射成与 auth 侧一致的单点失败 BizError（fail-closed 拒）。"""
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


def build_current_user(
    *,
    user_id: uuid.UUID,
    verdict: Mapping[str, Any],
    selected_roles: tuple[str, ...] | None = None,
) -> CurrentUser:
    """由 auth 的权威裁决重建 ``CurrentUser``。

    **fail-closed**：``ok`` 不为真即抛 :func:`fail_current_user`；角色无法证明
    （非 list/含非 str/与 token 声明的 selected_roles 不一致）一律拒，
    绝不返回「角色为空但放行」的用户。
    """
    if not verdict.get("ok"):
        raise fail_current_user(verdict.get("cause"))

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

    permissions_raw = verdict.get("permissions")
    if not isinstance(permissions_raw, (list, tuple)) or any(
        not isinstance(permission, str) for permission in permissions_raw
    ):
        raise BizError(AuthErr.TOKEN_INVALID, "Account permissions cannot be proven")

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
        permissions=tuple(permissions_raw),
        email=None,
        phone=None,
        has_verified_contact=bool(verdict.get("has_verified_contact")),
        activated_at=activated_at,
    )
