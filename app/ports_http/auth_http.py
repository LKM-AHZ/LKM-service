"""service 侧跨仓调用 auth 的唯一通道：内部 HTTP 缝客户端。

**跨仓库只走网络，不走 import。** service 不再 import ``auth`` 包；所有跨仓能力
一律经本模块调 auth 的 ``/api/v1/auth/internal/*`` 端点。

设计要点：

- **fail-closed**：网络不可达 / 5xx / 畸形响应一律抛 :class:`AuthHttpUnavailable`。
  鉴权类调用拿不到裁决必须判 401/403，**绝不「连不上就放行」**。
- **熔断**：连续失败达阈值后短路，避免 auth 抖动时每个请求都等满超时。
- **内部共享令牌**：``Authorization: Bearer <auth_http_token>``，auth 侧
  ``_require_internal_token`` 校验（未配置/缺/错都 401）。
- **无 import 耦合**：本模块只依赖 ``core.config`` 与 httpx，不 import auth 任何模块。

与 auth 侧 ``auth/user_http.py`` 的关系：那份是 auth 进程内的客户端实现；本模块是
service 进程内的等价物。两者的**端点路径与响应契约必须逐字对齐**，故端点路径集中
在 :data:`_P` 中，便于两侧比对。
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

import httpx

from app.config import settings
from app.secrets import reveal

logger = logging.getLogger("lkm.auth_http")

#: auth 内部缝端点路径（相对 ``{auth_http_url}{api_prefix}``）。
#: 与 auth 侧 router 的实际挂载路径必须逐字一致——改这里必须同步改 auth 侧。
_P = {
    # —— 已有端点 ——
    "snapshot": "/auth/internal/users/{user_id}/snapshot",
    "snapshot_by_username": "/auth/internal/users/by-username/{username}/snapshot",
    "snapshot_batch": "/auth/internal/users/by-ids",
    "authz": "/auth/internal/authz",
    "grant": "/auth/internal/grant",
    "admin_ids": "/auth/internal/admin-ids",
    "admission": "/auth/internal/admission",
    "admission_count": "/auth/internal/admission/count",
    "admission_decide": "/auth/internal/admission/{user_id}",
    "audit": "/auth/internal/audit",
    "verify_password": "/auth/internal/verify-password",
    "bot_ticket": "/auth/internal/bot-ticket",
    "jti_blocked": "/auth/internal/jti-blocked/{jti}",
    "audit_export": "/auth/internal/audit/export",
    # —— 本次新增端点（任务 3：消除跨库直连）——
    "snapshot_list": "/auth/internal/users/snapshots",
    "snapshot_count_active": "/auth/internal/users/count-active",
    "snapshot_count_by_day": "/auth/internal/users/count-by-day",
    "chat_search": "/auth/internal/chat/users/search",
    "chat_by_chat_uids": "/auth/internal/chat/profiles/by-chat-uids",
    "chat_by_user_ids": "/auth/internal/chat/profiles/by-user-ids",
    "chat_resolve_uids": "/auth/internal/chat/resolve-uids",
    "chat_ban_get": "/auth/internal/chat/bans/{user_id}",
    "chat_ban_set": "/auth/internal/chat/bans/{user_id}",
    "chat_ban_clear": "/auth/internal/chat/bans/{user_id}",
    "chat_ban_list": "/auth/internal/chat/bans",
    "sessions_list": "/auth/internal/sessions/{user_id}",
    "sessions_children": "/auth/internal/sessions/{user_id}/{parent_id}/children",
    "sessions_devices": "/auth/internal/sessions/{user_id}/devices",
    "sessions_revoke": "/auth/internal/sessions/{user_id}/{session_id}",
    "sessions_revoke_others": "/auth/internal/sessions/{user_id}/revoke-others",
    "sessions_revoke_device": "/auth/internal/sessions/{user_id}/devices/{device_id}",
    "sessions_revoke_other_devices": "/auth/internal/sessions/{user_id}/devices/revoke-others",
    "sessions_rename_device": "/auth/internal/sessions/{user_id}/devices/{device_id}",
    "profile_badge": "/auth/internal/profile/{user_id}/badge",
    "profile_activate": "/auth/internal/profile/{user_id}/activate",
    "oauth_grants": "/auth/internal/oauth/grants/{user_id}",
    "oauth_grant_delete": "/auth/internal/oauth/grants/{user_id}/{client_id}",
    "oauth_grant_scopes": "/auth/internal/oauth/grants/{user_id}/{client_id}/scopes",
    "pw_hash": "/auth/internal/pwd/hash",
    "pw_verify": "/auth/internal/pwd/verify",
    "verify_key_refresh": "/auth/internal/verify-key/refresh",
    "verify_key_status": "/auth/internal/verify-key/status",
    "session_pair": "/auth/internal/session-pair",
    "user_dim_reconcile": "/auth/internal/user-dim/reconcile",
    "user_dim_sync": "/auth/internal/user-dim/sync",
    "demo_user": "/auth/internal/demo-user",
    "channels": "/auth/internal/channels",
}


class AuthHttpUnavailable(RuntimeError):
    """auth 内部缝不可用（网络/5xx/畸形/熔断）。

    调用方**必须**把它转成 fail-closed 的业务错误（鉴权类 → 401/403），
    绝不能当作「放行」或「空结果」。
    """


class _Circuit:
    """极简熔断器：连续失败达阈值即短路，冷却后放行一次探测。

    避免 auth 抖动时每个请求都等满 ``auth_http_timeout_s``——那会让整个 backend
    在 auth 挂掉时一起拖死（每个请求 +3s）。
    """

    def __init__(self) -> None:
        self._failures = 0
        self._opened_at = 0.0

    def check(self) -> None:
        if self._failures < settings.auth_http_circuit_failures:
            return
        elapsed = time.monotonic() - self._opened_at
        if elapsed < settings.auth_http_circuit_reset_s:
            raise AuthHttpUnavailable(
                f"auth 缝熔断中（{self._failures} 次连续失败，"
                f"{settings.auth_http_circuit_reset_s - elapsed:.1f}s 后重试）"
            )
        # 冷却结束：放行一次探测，成功即清零，失败则重新计时。
        self._failures = settings.auth_http_circuit_failures - 1

    def record_success(self) -> None:
        self._failures = 0

    def record_failure(self) -> None:
        self._failures += 1
        if self._failures >= settings.auth_http_circuit_failures:
            self._opened_at = time.monotonic()


_circuit = _Circuit()


def _base() -> str:
    """auth 内部缝基址（去掉尾部斜杠）。未配置即 fail-closed。"""
    base = (settings.auth_http_url or "").strip().rstrip("/")
    if not base:
        raise AuthHttpUnavailable("auth_http_url 未配置：跨仓只走网络，无法定位 auth")
    return base


def _url(path: str, **fmt: Any) -> str:
    return f"{_base()}{settings.api_prefix}{path.format(**fmt)}"


def _headers() -> dict[str, str]:
    token = reveal(settings.auth_http_token)
    if not token:
        raise AuthHttpUnavailable("auth_http_token 未配置：内部缝拒绝无凭据调用")
    return {"Authorization": f"Bearer {token}"}


def _build_client() -> httpx.AsyncClient:
    timeout = settings.auth_http_timeout_s
    return httpx.AsyncClient(
        timeout=httpx.Timeout(
            connect=timeout, read=timeout, write=timeout, pool=timeout
        ),
        limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
    )


async def request(
    method: str,
    path: str,
    *,
    label: str,
    json: Any = None,
    params: dict[str, Any] | None = None,
    **fmt: Any,
) -> Any:
    """经内部缝发一次请求，返回解析后的 JSON。

    任何网络错误 / 非 2xx / 非 JSON 响应 → :class:`AuthHttpUnavailable`（fail-closed）。
    重试只针对连接类错误（幂等性由调用方保证：重试仅用于 GET 与带幂等键的写）。
    """
    _circuit.check()
    url = _url(path, **fmt)
    last_exc: Exception | None = None

    for attempt in range(max(1, settings.auth_http_retries + 1)):
        try:
            async with _build_client() as client:
                resp = await client.request(
                    method, url, headers=_headers(), json=json, params=params
                )
        except (httpx.HTTPError, OSError) as exc:
            last_exc = exc
            logger.warning("auth 缝请求失败(%s) attempt=%d: %s", label, attempt, exc)
            continue

        if resp.status_code >= 500:
            last_exc = AuthHttpUnavailable(f"{label}: auth 返回 {resp.status_code}")
            logger.warning("auth 缝 5xx(%s): %s", label, resp.status_code)
            continue

        if resp.status_code >= 400:
            # 4xx 是**业务裁决**（如 401/403/404），不是可用性问题：不熔断、不重试，
            # 交给调用方按状态码判成败。
            _circuit.record_success()
            return {"__status__": resp.status_code, "__body__": _safe_json(resp)}

        _circuit.record_success()
        return _safe_json(resp)

    _circuit.record_failure()
    raise AuthHttpUnavailable(f"{label}: auth 内部缝不可用") from last_exc


def _safe_json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError as exc:
        raise AuthHttpUnavailable(
            f"auth 返回非 JSON 响应（{resp.status_code}）"
        ) from exc


def is_ok(payload: Any) -> bool:
    """内部契约判定：4xx 或显式 ``ok=False`` 都视为未通过。"""
    if not isinstance(payload, dict):
        return False
    if "__status__" in payload:
        return False
    return payload.get("ok", True) is not False


def status_of(payload: Any) -> int:
    """取内部裁决返回的 HTTP 状态（无则 200）。"""
    if isinstance(payload, dict):
        return int(payload.get("__status__", 200))
    return 200


def body_of(payload: Any) -> Any:
    """剥掉内部包装，取业务体。"""
    if isinstance(payload, dict) and "__body__" in payload:
        return payload["__body__"]
    return payload


# ── 便捷封装：按端点语义包一层，调用方少写样板 ──────────────────────────


async def get(
    path: str, *, label: str, params: dict[str, Any] | None = None, **fmt: Any
) -> Any:
    return await request("GET", path, label=label, params=params, **fmt)


async def post(path: str, *, label: str, json: Any = None, **fmt: Any) -> Any:
    return await request("POST", path, label=label, json=json, **fmt)


async def delete(path: str, *, label: str, **fmt: Any) -> Any:
    return await request("DELETE", path, label=label, **fmt)


def _uuid_list(ids: list[uuid.UUID]) -> list[str]:
    return [str(i) for i in ids]
