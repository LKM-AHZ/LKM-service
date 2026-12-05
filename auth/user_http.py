"""AUTH 读面 HTTP client（M3 B1.2）：把单用户快照 miss 回填跨进程送到 AUTH 读端点。

背景：A1/A6 已把身份读面收敛进 ``auth.snapshot`` 单态内存缝 + ``user:snap`` 缓存；当
AUTH 被部署成**独立进程**（B1.1 ``auth.main`` + compose ``auth``）后，在线读路径（本
monolith 进程缓存 miss）应跨 HTTP 打到 AUTH 进程自己的读端点，而非就地触业务 DB ——
这是 B1.2 在此 build 的「内部读缝 HTTP 化」client。

职责边界 / 不变量：
- **只读缝冻结字段**：本 client 从 wire 校验并切出 ``_SNAP_FIELDS``（frozen、零 PII/凭证），
  不透出 email/phone/hashed_password。url/token 全部来自 config。它**不 import
  ``auth.snapshot``**（快照在调用方侧重建），避免反向循环。
- **fail-open 契约**：任一不可用／超时／4xx/5xx／畸形体都抛 ``UserHttpUnavailable``，
  由调用方（``auth.snapshot.get_user_snapshot``）**回落本进程 DB**，绝不因 AUTH 抖动 crash
  / 以 stale 当 truth。
- **authoritative not-found**：AUTH 明确回 404、或信封 ``data`` 为 null（存在与否由权威裁决）
  → 返回 ``(None, None)`` 且**不抛**——这是权威答案而非故障；调用方不会 fallback DB、也不会缓存。
- wire 信封（内部、非 ApiResp）：``{"data": <冻结字段 dict|null>, "sv": <int|null>}``。
  ``sv`` 是 AUTH 端按 User.updated_at 派生的来源版本（同 ``user_cache.version_of_updated_at``，
  跨进程可比），供 consumer 以真实来源版本做缓存 CAS，不捏造版本。
- 双形态退役后 app realm 恒走本 client（生产由配置校验强制内部缝地址/令牌；缺配置时
  请求 fail-closed）。此模块仅 auth 内部用、被 auth.snapshot 等引用，不新增业务→edge。
"""

from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import quote

import httpx

from auth.circuit_breaker import auth_http_breaker
from core.config import settings
from core.contracts import (
    USER_SNAPSHOT_FIELDS,
    USER_SNAPSHOT_OPTIONAL_DEFAULTS,
    USER_SNAPSHOT_OPTIONAL_FIELDS,
)
from core.err import AuthErr, BizError, CommonErr
from core.secrets import reveal

_SNAP_FIELDS: tuple[str, ...] = USER_SNAPSHOT_FIELDS
_SNAP_OPTIONAL_FIELDS: tuple[str, ...] = USER_SNAPSHOT_OPTIONAL_FIELDS

# 可注入的 AsyncClient 工厂：默认 None → httpx.AsyncClient(timeout)。测试经 monkeypatch 换成
# 返回 ``httpx.MockTransport`` 假 transport 的 client，即可离线端到端驱动 w/ 真 httpx 解析。
_client_factory: Any = None


class UserHttpUnavailable(Exception):
    """internal seam 不可用/失败：调用方按各自契约 fail-open（读）或 fail-closed（写/裁决）。"""


def _endpoint_path(user_id: uuid.UUID) -> str:
    """拼该用户读端点的绝对路径（api_prefix 前缀 + 内部 auth router 路径）。"""
    return f"{settings.api_prefix}/auth/internal/users/{user_id}/snapshot"


def _build_client() -> httpx.AsyncClient:
    """每请求级 client + 配置超时/**连接层**重试；测试可注入假 transport（注入缝不变）。

    重试只走 ``AsyncHTTPTransport(retries=)``：httpx 仅在**连接建立失败**时重试，已发出的
    请求不重试。刻意不重试 5xx/4xx——业务性失败重试会放大副作用，fail-closed 缝重试只会把
    每次拒绝的时延拉长。
    """
    if _client_factory is not None:
        return _client_factory()
    return httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(
            retries=max(0, int(settings.auth_http_retries))
        ),
        timeout=httpx.Timeout(settings.auth_http_timeout_s),
    )


async def _request(
    method: str,
    url: str,
    *,
    label: str,
    headers: dict[str, str],
    **kwargs: Any,
) -> httpx.Response:
    """发一次出站 HTTP 并把结果喂给熔断器；网络/超时 → 抛 ``UserHttpUnavailable``。

    统一各地请求的出站语义（原各端点各自 try/except，现收口到一处，避免漏喂熔断器）：
    - 熔断 open：**不发请求**直接抛 ``UserHttpUnavailable``——熔断只让失败更快，调用方仍按
      fail-open/fail-closed 各自契约处理，绝不因此变成成功。
    - 网络错误/超时/5xx 记失败；其余（含权威 404）视为 AUTH 可达并给出答案，记成功。
    """
    if not auth_http_breaker.allow():
        raise UserHttpUnavailable(f"{label} circuit open")
    try:
        async with _build_client() as client:
            resp = await client.request(method, url, headers=headers, **kwargs)
    except httpx.HTTPError as exc:
        auth_http_breaker.record_failure()
        raise UserHttpUnavailable(f"{label} failed: {exc}") from None
    if resp.status_code >= 500:
        auth_http_breaker.record_failure()
    else:
        auth_http_breaker.record_success()
    return resp


async def fetch_user_http_payload(
    user_id: uuid.UUID,
) -> tuple[dict[str, Any] | None, int | None]:
    """经 AUTH 读端点按 id 拉单用户快照**冻结字段 dict**。返回 ``(fields_dict, source_version)``。

    - AUTH 404／信封 ``data`` 为 null（权威不存在）→ ``(None, None)``，不抛。
    - 任何 401/其他 4xx/5xx/网络/超时/畸形 JSON/缺字段 → 抛 ``UserHttpUnavailable``，
      调用方按 **fail-open 回落本进程 DB**（绝不以失败当"用户不存在"，绝不把不完整当 truth）。
    - ``fields_dict`` 已保证含全部 ``_SNAP_FIELDS`` 键（键就在名面上），可直接重建快照。
    """
    url = f"{settings.auth_http_url}{_endpoint_path(user_id)}"
    resp = await _request("GET", url, label="auth_http request", headers=_headers())
    return _parse_snapshot_payload(resp)


async def fetch_user_http_payload_by_username(
    username: str,
) -> tuple[dict[str, Any] | None, int | None]:
    """经 AUTH 读端点按**用户名**拉单用户快照；语义同 :func:`fetch_user_http_payload`。"""
    quoted = quote(username, safe="")
    url = (
        f"{settings.auth_http_url}{settings.api_prefix}"
        f"/auth/internal/users/by-username/{quoted}/snapshot"
    )
    resp = await _request("GET", url, label="auth_http request", headers=_headers())
    return _parse_snapshot_payload(resp)


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {reveal(settings.auth_http_token)}",
        "Accept": "application/json",
    }


def _parse_snapshot_payload(
    resp: httpx.Response,
) -> tuple[dict[str, Any] | None, int | None]:
    """信封 ``{data, sv}`` → ``(fields_dict|None, sv|None)``；404/null 即权威不存在。"""
    if resp.status_code == 404:
        # 权威不存在：调用方以 None 语义返回，不 fail-open、不缓存缺行。
        return None, None
    if resp.status_code != 200:
        raise UserHttpUnavailable(f"auth_http unexpected status {resp.status_code}")

    payload = _coerce_json(resp)
    if "data" not in payload:
        raise UserHttpUnavailable("auth_http payload missing data")
    data_obj = payload["data"]
    if data_obj is None:
        # 信封内明确无此行 == 权威不存在。
        return None, None
    return _to_fields_or_unavailable(data_obj), _coerce_sv(payload.get("sv"))


async def fetch_users_http_batch(
    user_ids: list[uuid.UUID],
) -> dict[uuid.UUID, tuple[dict[str, Any] | None, int | None]]:
    """经 AUTH 读端点**一次**拉一批快照（M6.5），返回 ``{user_id: (fields_dict|None, sv|None)}``。

    调用方保证单次 ``len(user_ids) <= snapshot.BATCH_IDS_MAX``（超限端点回 400 → 本函数抛
    ``UserHttpUnavailable``）；返回的 dict 覆盖入参里的全部 id（权威不存在 → ``(None, None)``）。

    - 与单条 :func:`fetch_user_http_payload` 同纪律：任何 4xx/5xx/网络/超时/畸形 JSON/缺字段
      → 抛 ``UserHttpUnavailable``，由调用方按「整块跳过」处理（跨 realm 批量展示读无本地
      回退可抛，见 ``auth.snapshot._retrieve_fields_batch``）。
    - 不再逐 id 往返：`len(ids) = N` 时 HTTP 调用数为 ``⌈N / BATCH_IDS_MAX⌉``（由调用方分块）。
    """
    url = f"{settings.auth_http_url}{settings.api_prefix}/auth/internal/users/by-ids"
    headers = {
        "Authorization": f"Bearer {reveal(settings.auth_http_token)}",
        "Accept": "application/json",
    }
    params = {"ids": ",".join(str(i) for i in user_ids)}
    resp = await _request(
        "GET", url, label="auth_http batch request", headers=headers, params=params
    )

    if resp.status_code != 200:
        raise UserHttpUnavailable(
            f"auth_http batch unexpected status {resp.status_code}"
        )

    payload = _coerce_json(resp)
    items = payload.get("items")
    if not isinstance(items, list):
        raise UserHttpUnavailable("auth_http batch payload missing items")
    out: dict[uuid.UUID, tuple[dict[str, Any] | None, int | None]] = {}
    for item in items:
        if not isinstance(item, dict) or "user_id" not in item:
            raise UserHttpUnavailable("auth_http batch malformed item")
        try:
            uid = uuid.UUID(str(item["user_id"]))
        except (TypeError, ValueError):
            raise UserHttpUnavailable("auth_http batch malformed user_id") from None
        # 同单条信封：缺 data 键是畸形（抛 Unavailable 整块跳过），只有显式 null 才是
        # 「权威不存在」。.get 会把两者混成一个 None。
        if "data" not in item:
            raise UserHttpUnavailable("auth_http batch item missing data")
        data = item["data"]
        if data is None:
            out[uid] = (None, None)  # 权威不存在（与单条信封同义）
            continue
        out[uid] = (_to_fields_or_unavailable(data), _coerce_sv(item.get("sv")))
    return out


def _coerce_json(resp: httpx.Response) -> dict[str, Any]:
    """Response → dict；非 JSON/非对象一律判畸形 → fail-open。"""
    try:
        parsed = resp.json()
    except Exception as exc:
        raise UserHttpUnavailable(f"auth_http bad json: {exc}") from None
    if not isinstance(parsed, dict):
        raise UserHttpUnavailable("auth_http payload not an object")
    return parsed


def _coerce_sv(value: Any) -> int | None:
    """sv 字段：**真 int** → 原值；缺失/坏值 → None（调用方按无来源版本处理，仍可写缓存）。

    只认 ``int`` 而非任意 int-ish：``int(3.9)`` 会把浮点截断成 3、``int(True)`` 得 1，
    于是一个被写坏的 sv 会变成「看似合理但错误」的来源版本，被拿去给 write_if_newer 做
    CAS 判断，可能覆盖掉更新的缓存——本该按「无 sv」fail-open 处理。
    """
    if value is None or isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _to_fields_or_unavailable(data: Any) -> dict[str, Any]:
    """信封 ``data`` → 冻结字段 dict（必填键齐全）；对象/缺必填一律 fail-open。

    可选字段（后加的 bio）缺键时取默认值，兼容旧 AUTH 进程的 wire。
    """
    if not isinstance(data, dict):
        raise UserHttpUnavailable("auth_http malformed snapshot: data not object")
    missing = [f for f in _SNAP_FIELDS if f not in data]
    if missing:
        raise UserHttpUnavailable(f"auth_http malformed snapshot, missing={missing}")
    fields = {f: data[f] for f in _SNAP_FIELDS}
    for f in _SNAP_OPTIONAL_FIELDS:
        fields[f] = data.get(f, USER_SNAPSHOT_OPTIONAL_DEFAULTS[f])
    return fields


_AUTHZ_FIELDS: tuple[str, ...] = ("ok", "account_level", "role")


async def authorize_via_seam(
    *,
    user_id: uuid.UUID,
    expect_token_version: int,
    iat_ts: float | int | None,
    require_admin: bool = False,
    jti: str | None = None,
    selected_roles: tuple[str, ...] | None = None,
) -> dict[str, object]:
    """经 AUTH internal authz 端点裁决一次会话：返回 ``{"ok","cause","account_level","role"}``。

    **鉴权缝 = fail-closed**（与快照读缝的 fail-open 相反）：鉴权“拿不到/异常”必须以拒绝收场，
    不能保守回落本进程（拆库后本就无本地 auth 真值可退）。故任何网络/超时/4xx/5xx/畸形 → 抛
    ``UserHttpUnavailable``，由 deps 按“不可用即拒”（403）处理。app realm 恒走此缝。
    """
    url = f"{settings.auth_http_url}{settings.api_prefix}/auth/internal/authz"
    headers = {
        "Authorization": f"Bearer {reveal(settings.auth_http_token)}",
        "Accept": "application/json",
    }
    body = {
        "user_id": str(user_id),
        "expect_token_version": expect_token_version,
        "iat_ts": iat_ts,
        "require_admin": require_admin,
        "jti": jti,
    }
    if selected_roles is not None:
        body["selected_roles"] = list(selected_roles)
    resp = await _request(
        "POST", url, label="auth_http authz request", headers=headers, json=body
    )

    if resp.status_code != 200:
        raise UserHttpUnavailable(
            f"auth_http authz unexpected status {resp.status_code}"
        )

    payload = _coerce_json(resp)
    for f in _AUTHZ_FIELDS:
        if f not in payload:
            raise UserHttpUnavailable(f"auth_http authz missing field {f}")
    # fail-closed 面上只认真正的 JSON 布尔：{"ok": "false"}/{"ok": 1} 这类畸形体若被
    # bool() 强转成 truthy 就是放行，等于把服务端/网关的一次抖动变成越权。
    ok = payload.get("ok")
    if not isinstance(ok, bool):
        raise UserHttpUnavailable("auth_http authz malformed ok flag")
    active_roles = payload.get("active_roles")
    if ok and (
        not isinstance(active_roles, list)
        or any(not isinstance(role, str) for role in active_roles)
    ):
        raise UserHttpUnavailable("auth_http authz malformed active_roles")
    return {
        "ok": ok,
        "cause": payload.get("cause"),
        "account_level": payload.get("account_level"),
        "role": payload.get("role"),
        "active_roles": active_roles,
    }


_GRANT_FIELDS: tuple[str, ...] = ("changed",)


async def grant_via_seam(
    *,
    kind: str,
    user_id: uuid.UUID,
    unlock_level: str | None = None,
    unlock_role: str | None = None,
) -> int:
    """经 AUTH internal 写端点执行一次单向升权，返回 ``changed``（0=无真实改动/1=已升权并 bump token）。

    ``kind`` ∈ {"exam_unlock", "incubation"}（与 ``/auth/internal/grant`` 的 ``_GrantIn.kind`` 同源）。
    本函数不带回退本地 DB。
    """
    url = f"{settings.auth_http_url}{settings.api_prefix}/auth/internal/grant"
    headers = {
        "Authorization": f"Bearer {reveal(settings.auth_http_token)}",
        "Accept": "application/json",
    }
    body: dict[str, object] = {"kind": kind, "user_id": str(user_id)}
    if unlock_level is not None:
        body["unlock_level"] = unlock_level
    if unlock_role is not None:
        body["unlock_role"] = unlock_role
    resp = await _request(
        "POST", url, label="auth_http grant request", headers=headers, json=body
    )

    if resp.status_code != 200:
        raise UserHttpUnavailable(
            f"auth_http grant unexpected status {resp.status_code}"
        )

    payload = _coerce_json(resp)
    for f in _GRANT_FIELDS:
        if f not in payload:
            raise UserHttpUnavailable(f"auth_http grant missing field {f}")
    try:
        return int(payload["changed"])
    except (TypeError, ValueError):
        raise UserHttpUnavailable(
            f"auth_http grant malformed changed={payload['changed']!r}"
        ) from None


_VERIFY_FIELDS: tuple[str, ...] = ("ok", "user_id", "username")


async def fetch_admin_ids_via_seam() -> list[uuid.UUID]:
    """经 AUTH internal 端点取管理员 user id 列表（每日待办摘要收件人）。

    fail-closed：任何非 200/畸形体抛 ``UserHttpUnavailable``——拿不到收件人就不发摘要，
    绝不猜或回落到业务库（那里没有 users 表）。
    """
    url = f"{settings.auth_http_url}{settings.api_prefix}/auth/internal/admin-ids"
    headers = {
        "Authorization": f"Bearer {reveal(settings.auth_http_token)}",
        "Accept": "application/json",
    }
    resp = await _request(
        "GET", url, label="auth_http admin-ids request", headers=headers
    )
    if resp.status_code != 200:
        raise UserHttpUnavailable(
            f"auth_http admin-ids unexpected status {resp.status_code}"
        )
    payload = _coerce_json(resp)
    ids = payload.get("ids")
    if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids):
        raise UserHttpUnavailable("auth_http admin-ids malformed ids")
    try:
        return [uuid.UUID(i) for i in ids]
    except ValueError:
        raise UserHttpUnavailable("auth_http admin-ids malformed uuid") from None


async def fetch_admission_users_via_seam(status: str) -> list[dict[str, Any]]:
    """经 AUTH internal 端点按准入状态列用户（含 email，仅内部缝）。"""
    url = f"{settings.auth_http_url}{settings.api_prefix}/auth/internal/admission"
    headers = {
        "Authorization": f"Bearer {reveal(settings.auth_http_token)}",
        "Accept": "application/json",
    }
    resp = await _request(
        "GET",
        url,
        label="auth_http admission list request",
        headers=headers,
        params={"status": status},
    )
    if resp.status_code == 422:
        raise BizError(CommonErr.INVALID_INPUT, "unknown admission status")
    if resp.status_code != 200:
        raise UserHttpUnavailable(
            f"auth_http admission list unexpected status {resp.status_code}"
        )
    payload = _coerce_json(resp)
    items = payload.get("items")
    if not isinstance(items, list) or any(not isinstance(i, dict) for i in items):
        raise UserHttpUnavailable("auth_http admission list malformed items")
    return items


async def fetch_admission_count_via_seam(status: str) -> int:
    """经 AUTH internal 端点取准入计数（后台角标/待办聚合）。"""
    url = f"{settings.auth_http_url}{settings.api_prefix}/auth/internal/admission/count"
    headers = {
        "Authorization": f"Bearer {reveal(settings.auth_http_token)}",
        "Accept": "application/json",
    }
    resp = await _request(
        "GET",
        url,
        label="auth_http admission count request",
        headers=headers,
        params={"status": status},
    )
    if resp.status_code == 422:
        raise BizError(CommonErr.INVALID_INPUT, "unknown admission status")
    if resp.status_code != 200:
        raise UserHttpUnavailable(
            f"auth_http admission count unexpected status {resp.status_code}"
        )
    payload = _coerce_json(resp)
    count = payload.get("count")
    if not isinstance(count, int):
        raise UserHttpUnavailable("auth_http admission count malformed count")
    return count


async def decide_admission_via_seam(
    *,
    user_id: uuid.UUID,
    action: str,
    reviewer_id: uuid.UUID,
    reason: str | None = None,
) -> dict[str, Any]:
    """经 AUTH internal 端点 approve/reject 一个待审账号，返回更新后的行。"""
    url = f"{settings.auth_http_url}{settings.api_prefix}/auth/internal/admission/{user_id}"
    headers = {
        "Authorization": f"Bearer {reveal(settings.auth_http_token)}",
        "Accept": "application/json",
    }
    body: dict[str, object] = {
        "action": action,
        "reviewer_id": str(reviewer_id),
    }
    if reason is not None:
        body["reason"] = reason
    resp = await _request(
        "POST",
        url,
        label="auth_http admission decision request",
        headers=headers,
        json=body,
    )
    if resp.status_code == 404:
        raise BizError(AuthErr.USER_NOT_FOUND)
    if resp.status_code == 409:
        raise BizError(CommonErr.CONFLICT, "该申请已审核或不在待审状态")
    if resp.status_code != 200:
        raise UserHttpUnavailable(
            f"auth_http admission decision unexpected status {resp.status_code}"
        )
    payload = _coerce_json(resp)
    if not isinstance(payload.get("user_id"), str):
        raise UserHttpUnavailable("auth_http admission decision malformed payload")
    return payload


async def write_audit_via_seam(
    *,
    user_id: uuid.UUID | None,
    action: str,
    detail: str | None = None,
    ip_address: str | None = None,
) -> None:
    """经 AUTH internal 写端点落一条审计（业务 realm 不能直写 ``auth.audit_logs``）。

    **fail-closed**：4xx/5xx/网络/超时/畸形体一律抛 ``UserHttpUnavailable``，调用方必须让
    业务事务失败——宁可这次审核/删除不生效，也不留下“做了但没审计”的记录。``user_id=None``
    是合法值（无主体的系统动作），与 ``audit_logs.user_id`` 可空一致。
    """
    url = f"{settings.auth_http_url}{settings.api_prefix}/auth/internal/audit"
    headers = {
        "Authorization": f"Bearer {reveal(settings.auth_http_token)}",
        "Accept": "application/json",
    }
    body: dict[str, object] = {"action": action}
    if user_id is not None:
        body["user_id"] = str(user_id)
    if detail is not None:
        body["detail"] = detail
    if ip_address is not None:
        body["ip_address"] = ip_address
    resp = await _request(
        "POST", url, label="auth_http audit request", headers=headers, json=body
    )

    if resp.status_code != 200:
        raise UserHttpUnavailable(
            f"auth_http audit unexpected status {resp.status_code}"
        )

    payload = _coerce_json(resp)
    if payload.get("ok") is not True:
        raise UserHttpUnavailable("auth_http audit malformed ok flag")


async def verify_password_via_seam(
    *, username: str, password: str
) -> dict[str, object]:
    """经 AUTH internal 端点校验 Basic 凭证，返回 ``{"ok", "user_id", "username"}``。

    ``ok=False``（用户不存在／无密码／口令不匹配）是**权威否答**而非故障，照常返回；
    ``user_id``/``username`` 仅在 ok=True 时有值，调用方据此做属主判定。
    """
    url = f"{settings.auth_http_url}{settings.api_prefix}/auth/internal/verify-password"
    headers = {
        "Authorization": f"Bearer {reveal(settings.auth_http_token)}",
        "Accept": "application/json",
    }
    body = {"username": username, "password": password}
    resp = await _request(
        "POST",
        url,
        label="auth_http verify-password request",
        headers=headers,
        json=body,
    )

    if resp.status_code != 200:
        raise UserHttpUnavailable(
            f"auth_http verify-password unexpected status {resp.status_code}"
        )

    payload = _coerce_json(resp)
    for f in _VERIFY_FIELDS:
        if f not in payload:
            raise UserHttpUnavailable(f"auth_http verify-password missing field {f}")
    # 与 authz 缝同纪律：只认真正的 JSON 布尔。{"ok": "false"}/{"ok": 1} 这类畸形体若被 bool()
    # 强转成 truthy 就是放行，等于把一次服务端/网关抖动变成越权认证。
    ok = payload.get("ok")
    if not isinstance(ok, bool):
        raise UserHttpUnavailable("auth_http verify-password malformed ok flag")
    return {
        "ok": ok,
        "user_id": payload.get("user_id"),
        "username": payload.get("username"),
    }


_BOT_TICKET_FIELDS: tuple[str, ...] = ("ticket", "expires_in")


async def mint_bot_sso_ticket(
    *, user_id: uuid.UUID, account_level: str = "admin"
) -> dict[str, object]:
    """经 AUTH internal 端点铸一次性 bot 面板 SSO 票据，返回 ``{"ticket", "expires_in"}``。"""
    url = f"{settings.auth_http_url}{settings.api_prefix}/auth/internal/bot-ticket"
    headers = {
        "Authorization": f"Bearer {reveal(settings.auth_http_token)}",
        "Accept": "application/json",
    }
    body = {"user_id": str(user_id), "account_level": account_level}
    resp = await _request(
        "POST", url, label="auth_http bot-ticket request", headers=headers, json=body
    )

    if resp.status_code != 200:
        raise UserHttpUnavailable(
            f"auth_http bot-ticket unexpected status {resp.status_code}"
        )

    payload = _coerce_json(resp)
    for f in _BOT_TICKET_FIELDS:
        if f not in payload:
            raise UserHttpUnavailable(f"auth_http bot-ticket missing field {f}")
    ticket = payload["ticket"]
    if not isinstance(ticket, str) or not ticket:
        raise UserHttpUnavailable(f"auth_http bot-ticket malformed ticket={ticket!r}")
    try:
        expires_in = int(payload["expires_in"])
    except (TypeError, ValueError):
        raise UserHttpUnavailable(
            f"auth_http bot-ticket malformed payload={payload!r}"
        ) from None
    return {"ticket": ticket, "expires_in": expires_in}
