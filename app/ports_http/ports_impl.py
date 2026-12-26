"""service 侧 ``core.ports`` 的 auth 域端口实现：全部经 HTTP 缝跨仓调用。

**跨仓库只走网络，不走 import。** 本模块不 import ``auth`` 包——9 个端口的实现
一律经 :mod:`app.ports_http.auth_http` 调 auth 的 ``/auth/internal/*`` 端点。

与 auth 侧 ``auth/ports_impl.py`` 的分工：

- auth 进程：``auth/ports_impl.py`` 直连自己的 auth 库（进程内，同仓，合法）
- service 进程：本模块经 HTTP 调 auth（跨仓，只走网络）

**fail-closed 铁律**：鉴权类端口（authz / verify_keys）拿不到裁决必须抛错，
绝不能返回 ``None`` 或「放行」——那等于匿名放行。

签名兼容：保留 auth 侧实现的 ``db`` 形参（app 侧大量调用点按位传参），但本侧
**忽略**它——跨仓后 service 不再持有 auth 库会话。忽略而非删形参，是为了不改动
任何调用点。
"""

from __future__ import annotations

import datetime
import types
import uuid
from typing import Any, Literal

from app.contracts import (
    USER_SNAPSHOT_FIELDS,
    USER_SNAPSHOT_OPTIONAL_DEFAULTS,
    UserManagementItem,
    UserSnapshot,
)
from app.err import AuthErr, BizError, CommonErr
from app.ports_http import auth_http as _http
from app.ports_http.auth_http import _P, AuthHttpUnavailable


def _chat_rows(payload: Any) -> list[dict[str, Any]]:
    """还原 auth 聊天读缝的 JSON 行：uuid 主键/datetime 列回到业务侧期望的类型。"""
    rows: list[dict[str, Any]] = []
    for raw in _http.body_of(payload).get("rows", []):
        row = dict(raw)
        if isinstance(row.get("user_id"), str):
            row["user_id"] = uuid.UUID(row["user_id"])
        for key in ("created_at", "updated_at"):
            if isinstance(row.get(key), str):
                row[key] = datetime.datetime.fromisoformat(row[key])
        rows.append(row)
    return rows


def _page_items(payload: Any) -> tuple[list[dict[str, Any]], int]:
    """把 auth 内部缝的 ``{"items": [...], "total": N}`` 还原成分页元组。"""
    body = _http.body_of(payload)
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list):
        raise AuthHttpUnavailable(
            f"auth 分页响应缺少 items（status={_http.status_of(payload)}, body={body!r}）"
        )
    rows = [item for item in items if isinstance(item, dict)]
    total = body.get("total", len(rows)) if isinstance(body, dict) else len(rows)
    return rows, int(total)


def _snapshot_from_fields(fields: dict[str, Any]) -> UserSnapshot:
    """把 auth 内部缝的冻结字段 dict 还原成业务侧 [UserSnapshot]。

    wire 上 ``user_id`` 是字符串、``activated_at`` 是 ISO 字符串；业务契约要求
    ``uuid.UUID`` / ``datetime``。可选项缺键时取默认值（旧 AUTH wire 兼容）。
    """
    data: dict[str, Any] = {
        key: fields.get(key)
        for key in (*USER_SNAPSHOT_FIELDS, *USER_SNAPSHOT_OPTIONAL_DEFAULTS)
    }
    for key, default in USER_SNAPSHOT_OPTIONAL_DEFAULTS.items():
        if data.get(key) is None:
            data[key] = default
    activated = data.get("activated_at")
    if isinstance(activated, str):
        data["activated_at"] = datetime.datetime.fromisoformat(activated)
    data["user_id"] = uuid.UUID(str(data["user_id"]))
    return UserSnapshot(**data)


# ─────────────────────────── authz：鉴权与票据 ───────────────────────────


class _AuthzImpl:
    """鉴权裁决：解签在本地（持公钥），裁决恒经 auth HTTP 缝。

    ``decode_access_token`` / ``decode_admin_access`` 在本地用**公钥**验签——
    service 只挂公钥（绝不下发私钥），验签不需要跨网。这与 auth 侧语义一致。
    """

    def decode_access_token(self, token: str) -> Any:
        from app.ports_http.jwt_verify import decode_access_token

        return decode_access_token(token)

    def decode_admin_access(self, token: str) -> Any:
        from app.ports_http.jwt_verify import decode_admin_access

        return decode_admin_access(token)

    def create_admin_access_token(
        self, user: Any, mfa_verified: bool = False, mfa_at: int | None = None
    ) -> str:
        """签发后台 access cookie —— service 侧**无签发权**（私钥只在 auth）。

        跨仓后签发必须由 auth 完成；本侧只调签发端点。
        """
        raise RuntimeError(
            "create_admin_access_token 需 auth 私钥签发，service 无签发权。"
            "后台 cookie 的签发面已收归 auth 进程（auth/admin_session.py）。"
        )

    async def resolve_current_user(self, token: str, db: Any = None) -> Any:
        """解签后经缝裁决；``db`` 保留签名但忽略（service 无 auth 库会话）。"""
        from app.ports_http.claims import parse_access_claims

        user_id, payload, selected_roles = parse_access_claims(token)
        return await self.resolve_via_seam(
            user_id,
            int(payload.get("token_version", 0)),
            payload.get("iat"),
            require_admin=False,
            jti=payload.get("jti"),
            selected_roles=selected_roles,
        )

    async def resolve_via_seam(
        self,
        user_id: uuid.UUID,
        expect_token_version: int,
        iat_ts: object,
        *,
        require_admin: bool,
        jti: str | None = None,
        selected_roles: tuple[str, ...] | None = None,
    ) -> Any:
        """经 ``/auth/internal/authz`` 裁决一次会话并重建 CurrentUser。

        缝不可用 → :class:`AuthHttpUnavailable`（调用方转 401/403，fail-closed）。
        """
        from app.ports_http.claims import build_current_user

        body: dict[str, Any] = {
            "user_id": str(user_id),
            "expect_token_version": expect_token_version,
            "iat_ts": iat_ts if isinstance(iat_ts, (int, float)) else None,
            "require_admin": require_admin,
            "jti": jti,
        }
        if selected_roles is not None:
            body["selected_roles"] = list(selected_roles)

        try:
            payload = await _http.post(
                _P["authz"], label="authz.resolve_via_seam", json=body
            )
        except AuthHttpUnavailable as exc:
            # 拿不到裁决必须 fail-closed 成 401（统一错误信封），不能让网络故障
            # 冒成 500 —— 那会把「auth 不可用」暴露给所有在线请求。
            raise BizError(AuthErr.TOKEN_INVALID, "Account state unavailable") from exc
        return build_current_user(
            user_id=user_id,
            verdict=_http.body_of(payload),
            selected_roles=selected_roles,
        )

    async def is_jti_blocked(self, jti: str | None) -> bool:
        """jti 是否已被吊销。缓存只用于加速拒绝，最终判据在 auth。

        auth 缝不可用时这里返回 False，让后续真正的裁决（resolve seam）以
        fail-closed 收口；若在本步抛错，会把「auth 不可用」变成 500。
        """
        if not jti:
            return False
        try:
            payload = await _http.get(
                _P["jti_blocked"], label="authz.is_jti_blocked", jti=jti
            )
        except AuthHttpUnavailable:
            return False
        return bool(_http.body_of(payload).get("blocked", False))


# ─────────────────────────── snapshot：身份快照读 ───────────────────────────


class _SnapshotImpl:
    """身份快照读：全部经缝，忽略传入的 ``db``。"""

    async def get_user_snapshot(
        self, db: Any, *, user_id: uuid.UUID
    ) -> UserSnapshot | None:
        payload = await _http.get(
            _P["snapshot"], label="snapshot.get_user_snapshot", user_id=user_id
        )
        body = _http.body_of(payload)
        fields = body.get("data") if isinstance(body, dict) else None
        return _snapshot_from_fields(fields) if isinstance(fields, dict) else None

    async def get_user_snapshot_by_username(
        self, db: Any, *, username: str
    ) -> UserSnapshot | None:
        payload = await _http.get(
            _P["snapshot_by_username"],
            label="snapshot.by_username",
            username=username,
        )
        body = _http.body_of(payload)
        fields = body.get("data") if isinstance(body, dict) else None
        return _snapshot_from_fields(fields) if isinstance(fields, dict) else None

    async def get_user_snapshot_batch(
        self, db: Any, *, user_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, UserSnapshot]:
        if not user_ids:
            return {}
        payload = await _http.get(
            _P["snapshot_batch"],
            label="snapshot.batch",
            params={"ids": ",".join(str(uid) for uid in user_ids)},
        )
        body = _http.body_of(payload)
        items = body.get("items") if isinstance(body, dict) else None
        if not isinstance(items, list):
            raise AuthHttpUnavailable("snapshot.batch: auth 响应缺少 items")
        out: dict[uuid.UUID, UserSnapshot] = {}
        for item in items:
            if not isinstance(item, dict) or "user_id" not in item:
                raise AuthHttpUnavailable("snapshot.batch: auth 响应条目畸形")
            fields = item.get("data")
            if not isinstance(fields, dict):
                continue
            try:
                snapshot = _snapshot_from_fields(fields)
            except (KeyError, TypeError, ValueError) as exc:
                raise AuthHttpUnavailable(
                    f"snapshot.batch: 快照字段无法还原（{exc}）"
                ) from exc
            out[snapshot.user_id] = snapshot
        return out

    async def list_user_snapshots(
        self,
        db: Any,
        *,
        q: str | None = None,
        offset: int = 0,
        limit: int = 50,
        include_pii: bool = False,
    ) -> tuple[list[UserManagementItem], int]:
        payload = await _http.get(
            _P["snapshot_list"],
            label="snapshot.list",
            params={
                "q": q,
                "offset": offset,
                "limit": limit,
                "include_pii": include_pii,
            },
        )
        body = _http.body_of(payload)
        items = body.get("items") if isinstance(body, dict) else None
        if not isinstance(items, list):
            raise AuthHttpUnavailable("snapshot.list: auth 响应缺少 items")
        rows: list[UserManagementItem] = []
        for item in items:
            if not isinstance(item, dict) or "id" not in item:
                raise AuthHttpUnavailable("snapshot.list: auth 响应条目畸形")
            created = item.get("created_at")
            rows.append(
                UserManagementItem(
                    id=uuid.UUID(str(item["id"])),
                    username=str(item.get("username", "")),
                    account_level=str(item.get("account_level", "")),
                    is_locked=bool(item.get("is_locked")),
                    created_at=(
                        datetime.datetime.fromisoformat(created)
                        if isinstance(created, str)
                        else created
                    ),
                    email=item.get("email"),
                    phone=item.get("phone"),
                )
            )
        total = body.get("total", 0) if isinstance(body, dict) else 0
        return rows, int(total)

    async def count_active_users(self, db: Any) -> int:
        payload = await _http.get(
            _P["snapshot_count_active"], label="snapshot.count_active"
        )
        return int(_http.body_of(payload).get("count", 0))

    async def user_count_by_day(
        self, db: Any, *, start: Any, days: int
    ) -> dict[datetime.date, int]:
        payload = await _http.get(
            _P["snapshot_count_by_day"],
            label="snapshot.count_by_day",
            params={"start": str(start), "days": days},
        )
        body = _http.body_of(payload)
        counts = body.get("counts") if isinstance(body, dict) else None
        if not isinstance(counts, dict):
            raise AuthHttpUnavailable("snapshot.count_by_day: auth 响应缺少 counts")
        return {
            datetime.date.fromisoformat(day): int(count)
            for day, count in counts.items()
        }


# ─────────────────────────── audit：审计写 ───────────────────────────


class _AuditImpl:
    """审计写：业务域写审计恒经缝（auth 库权威）。"""

    async def log_audit(
        self,
        db: Any,
        user_id: uuid.UUID | None,
        action: str,
        detail: str | None = None,
        ip_address: str | None = None,
    ) -> None:
        """写一条审计（调用方已持有 auth realm 会话的前提在跨仓后不再成立）。"""
        await self.record_audit(
            db, user_id, action, detail=detail, ip_address=ip_address
        )

    async def record_audit(
        self,
        db: Any,
        user_id: uuid.UUID | None,
        action: str,
        detail: str | None = None,
        ip_address: str | None = None,
    ) -> None:
        """业务域写审计：经 ``/auth/internal/audit``。**fail-closed**：失败抛错，
        调用方业务事务应随之回滚。"""
        await _http.post(
            _P["audit"],
            label="audit.record",
            json={
                "user_id": str(user_id) if user_id else None,
                "action": action,
                "detail": detail,
                "ip_address": ip_address,
            },
        )

    async def export_audit_logs(self, db: Any, client: Any, *, window: int) -> int:
        """导出审计到 ClickHouse：由 auth 侧执行（需 auth 库 + ClickHouse 凭据）。"""
        payload = await _http.post(
            _P["audit_export"], label="audit.export", json={"window": window}
        )
        return int(_http.body_of(payload).get("exported", 0))

    async def new_auth_session(self) -> Any:
        """**跨仓后不再提供**：service 不得直开 auth 库会话。

        保留方法名是为了让误用点立刻炸出可读错误，而不是静默拿到一个连不上的会话。
        正确做法是改用对应的 HTTP 端点（见 app/ports_http/auth_http.py 的 _P 表）。
        """
        raise RuntimeError(
            "new_auth_session 已废止：跨仓库只走网络，不走 import、不直连 auth 库。"
            "请改用 app.ports_http.auth_http 的对应内部端点。"
        )


# ─────────────────────────── users：用户运维与对账 ───────────────────────────


class _UsersImpl:
    """渠道/provider、用户运维与 user_dim 对账。"""

    def get_channel(self, channel_key: str) -> Any:
        """渠道定义：属 auth 进程内静态配置。

        跨仓后 service 不再直接读 auth 的渠道表——渠道语义（验证码通道）归 auth 所有，
        service 侧需要时经业务端点触发，而不是自己解释渠道配置。
        """
        raise RuntimeError(
            f"get_channel({channel_key!r}) 属 auth 进程内能力（渠道表在 auth）。"
            "service 侧不应直接解释渠道配置；请经 auth 的对外端点触发发送。"
        )

    def get_email_provider(self) -> Any:
        raise RuntimeError(
            "get_email_provider 属 auth 进程内能力（发信凭据在 auth），"
            "service 侧不应直接取 provider；请经 auth 的对外端点触发发信。"
        )

    def get_sms_provider(self) -> Any:
        raise RuntimeError(
            "get_sms_provider 属 auth 进程内能力（短信凭据在 auth），"
            "service 侧不应直接取 provider；请经 auth 的对外端点触发发信。"
        )

    async def ensure_demo_user(self, **kwargs: Any) -> Any:
        payload = await _http.post(
            _P["demo_user"], label="users.ensure_demo_user", json=kwargs
        )
        return uuid.UUID(str(_http.body_of(payload)["user_id"]))

    async def mint_bot_sso_ticket(
        self, user_id: Any, account_level: str = "admin"
    ) -> dict[str, Any]:
        payload = await _http.post(
            _P["bot_ticket"],
            label="users.mint_bot_sso_ticket",
            json={"user_id": str(user_id), "account_level": account_level},
        )
        return dict(_http.body_of(payload))

    async def verify_password(
        self, db: Any, username: str, password: str
    ) -> dict[str, Any] | None:
        """Basic 凭证校验：恒走缝；``db`` 忽略。"""
        payload = await _http.post(
            _P["verify_password"],
            label="users.verify_password",
            json={"username": username, "password": password},
        )
        # 4xx 是业务裁决（凭据错误/锁定/准入拒绝），按“未通过”收场；
        # 不能把错误信封当成功体返回，否则调用方会因缺字段崩成 500。
        if not _http.is_ok(payload):
            return None
        return _http.body_of(payload) or None

    async def verifypwd(self, plain: str, hashed: str) -> bool:
        payload = await _http.post(
            _P["pw_verify"],
            label="users.verifypwd",
            json={"plain": plain, "hashed": hashed},
        )
        return bool(_http.body_of(payload).get("match", False))

    async def hashpwd(self, plain: str) -> str:
        payload = await _http.post(
            _P["pw_hash"], label="users.hashpwd", json={"plain": plain}
        )
        return str(_http.body_of(payload)["hashed"])

    async def open_session_pair(self) -> Any:
        """开 auth 库会话对 —— **跨仓后废止**（service 不得直连 auth 库）。"""
        raise RuntimeError(
            "open_session_pair 已废止：service 不得直连 auth 库。请改用 HTTP 端点。"
        )

    async def reconcile_user_dim_periodic(self) -> int:
        payload = await _http.post(
            _P["user_dim_reconcile"],
            label="users.reconcile_periodic",
            json={"mode": "periodic"},
        )
        return int(_http.body_of(payload).get("reconciled", 0))

    async def reconcile_user_dim_incremental(
        self, src: Any, tgt: Any, *, window: int
    ) -> int:
        """增量对账：源/目标库由 auth 侧持有，service 不再传会话。"""
        payload = await _http.post(
            _P["user_dim_reconcile"],
            label="users.reconcile_incremental",
            json={"mode": "incremental", "window": window},
        )
        return int(_http.body_of(payload).get("reconciled", 0))

    async def sync_dim_for_ids(
        self, src: Any, tgt: Any, user_ids: list[uuid.UUID]
    ) -> int:
        payload = await _http.post(
            _P["user_dim_sync"],
            label="users.sync_dim_for_ids",
            json={"user_ids": _http._uuid_list(user_ids)},
        )
        return int(_http.body_of(payload).get("synced", 0))

    async def grant_exam_unlock_from_business(
        self,
        db: Any,
        user_id: uuid.UUID,
        *,
        unlock_level: str | None,
        unlock_role: str | None,
    ) -> None:
        await _http.post(
            _P["grant"],
            label="users.grant_exam_unlock",
            json={
                "kind": "exam_unlock",
                "user_id": str(user_id),
                "unlock_level": unlock_level,
                "unlock_role": unlock_role,
            },
        )

    async def grant_incubation_from_business(
        self, db: Any, applicant_id: uuid.UUID
    ) -> None:
        await _http.post(
            _P["grant"],
            label="users.grant_incubation",
            json={"kind": "incubation", "user_id": str(applicant_id)},
        )

    async def list_admin_ids(self, db: Any) -> list[uuid.UUID]:
        payload = await _http.get(_P["admin_ids"], label="users.list_admin_ids")
        return [uuid.UUID(str(i)) for i in _http.body_of(payload).get("ids", [])]

    async def list_admission_users(self, db: Any, status: str) -> list[dict[str, Any]]:
        payload = await _http.get(
            _P["admission"], label="users.list_admission", params={"status": status}
        )
        return list(_http.body_of(payload).get("items", []))

    async def count_admission_users(self, db: Any, status: str) -> int:
        payload = await _http.get(
            _P["admission_count"],
            label="users.count_admission",
            params={"status": status},
        )
        return int(_http.body_of(payload).get("count", 0))

    async def decide_admission(
        self,
        db: Any,
        *,
        user_id: uuid.UUID,
        action: Literal["approve", "reject"],
        reviewer_id: uuid.UUID,
        reason: str | None = None,
    ) -> dict[str, Any]:
        payload = await _http.post(
            _P["admission_decide"],
            label="users.decide_admission",
            user_id=user_id,
            json={
                "action": action,
                "reviewer_id": str(reviewer_id),
                "reason": reason,
            },
        )
        if "__status__" in payload:
            # 409（已审核）/404（不存在）等是业务裁决：把错误信封交还调用方，
            # 不能让路由把它当作 AdmissionUserItem 校验（那会变成 500）。
            status = _http.status_of(payload)
            body = _http.body_of(payload) or {}
            code = CommonErr.CONFLICT if status == 409 else CommonErr.NOT_FOUND
            raise BizError(code, str(body.get("message") or "admission decide failed"))
        return dict(_http.body_of(payload))


# ─────────────────────────── verify_keys：验签公钥 ───────────────────────────


class _VerifyKeysImpl:
    """验签公钥刷新与 passkey 挑战清理。"""

    async def refresh_verify_key(self) -> bool:
        """service 侧直接从 auth 的 JWKS 拉公钥（公钥面无需 auth 内部缝）。"""
        from app.ports_http.jwt_verify import refresh_public_key_from_jwks

        return await refresh_public_key_from_jwks()

    def verify_key_status(self) -> str:
        """验签能力自检：service 侧本地判定（公钥在本地，无需跨网）。"""
        from app.ports_http.jwt_verify import verification_status

        return "ok" if verification_status()["can_verify"] else "unavailable"

    async def start_verify_key_refresh(self) -> None:
        """公钥刷新后台任务：service 侧自行维护（拉 auth 的 JWKS），不经缝。"""
        from app.ports_http.jwt_verify import start_public_key_refresh

        await start_public_key_refresh()

    async def stop_verify_key_refresh(self) -> None:
        from app.ports_http.jwt_verify import stop_public_key_refresh

        await stop_public_key_refresh()

    async def cleanup_expired_challenges(self) -> None:
        """passkey 挑战清理：auth 库权威，由 auth 进程自持（service 不参与）。"""
        return None


# ─────────────────────────── chat_identity：聊天身份 ───────────────────────────


class _ChatIdentityImpl:
    """聊天身份读缝 + 封禁写缝（auth 库权威，全部经 HTTP）。"""

    async def search_users(self, db: Any, query: str | None, *, limit: int = 20) -> Any:
        payload = await _http.get(
            _P["chat_search"],
            label="chat.search_users",
            params={"q": query, "limit": limit},
        )
        return _chat_rows(payload)

    async def profiles_by_chat_uids(self, db: Any, chat_uids: list[str]) -> Any:
        payload = await _http.get(
            _P["chat_by_chat_uids"],
            label="chat.profiles_by_chat_uids",
            params={"uids": chat_uids},
        )
        return _chat_rows(payload)

    async def profiles_by_user_ids(self, db: Any, user_ids: list[uuid.UUID]) -> Any:
        payload = await _http.get(
            _P["chat_by_user_ids"],
            label="chat.profiles_by_user_ids",
            params={"ids": ",".join(_http._uuid_list(user_ids))},
        )
        return _chat_rows(payload)

    async def resolve_uids(self, db: Any, user_ids: list[uuid.UUID]) -> Any:
        payload = await _http.get(
            _P["chat_resolve_uids"],
            label="chat.resolve_uids",
            params={"ids": ",".join(_http._uuid_list(user_ids))},
        )
        body = _http.body_of(payload)
        return {
            uuid.UUID(str(uid)): value for uid, value in body.get("uids", {}).items()
        }

    async def get_active_ban(self, db: Any, user_id: uuid.UUID) -> Any:
        payload = await _http.get(
            _P["chat_ban_get"], label="chat.get_active_ban", user_id=user_id
        )
        return _http.body_of(payload).get("ban")

    async def set_ban(
        self,
        db: Any,
        user_id: uuid.UUID,
        *,
        until: Any,
        reason: str,
        created_by: uuid.UUID | None,
    ) -> Any:
        payload = await _http.post(
            _P["chat_ban_set"],
            label="chat.set_ban",
            user_id=user_id,
            json={
                "until": str(until) if until else None,
                "reason": reason,
                "created_by": str(created_by) if created_by else None,
            },
        )
        body = _http.body_of(payload).get("ban") or {}
        return types.SimpleNamespace(
            user_id=uuid.UUID(str(body["user_id"])),
            banned_until=(
                datetime.datetime.fromisoformat(body["banned_until"])
                if body.get("banned_until")
                else None
            ),
            reason=body.get("reason"),
        )

    async def clear_ban(self, db: Any, user_id: uuid.UUID) -> bool:
        payload = await _http.delete(
            _P["chat_ban_clear"], label="chat.clear_ban", user_id=user_id
        )
        return bool(_http.body_of(payload).get("cleared", False))

    async def list_bans(self, db: Any, *, offset: int = 0, limit: int = 50) -> Any:
        payload = await _http.get(
            _P["chat_ban_list"],
            label="chat.list_bans",
            params={"offset": offset, "limit": limit},
        )
        body = _http.body_of(payload)
        return body.get("rows", []), int(body.get("total", 0))


# ─────────────────────────── auth_sessions：登录会话 ───────────────────────────


class _AuthSessionsImpl:
    """登录会话读/撤销（refresh_tokens 在 auth 库）。"""

    async def list_sessions(
        self,
        db: Any,
        user_id: uuid.UUID,
        *,
        offset: int = 0,
        limit: int = 50,
        type: int | None = None,
        client_id: str | None = None,
        include_children: bool = True,
        current_hash: str | None = None,
    ) -> Any:
        payload = await _http.get(
            _P["sessions_list"],
            label="sessions.list",
            user_id=user_id,
            params={
                key: value
                for key, value in {
                    "offset": offset,
                    "limit": limit,
                    "type": type,
                    "client_id": client_id,
                    "include_children": include_children,
                    "current_hash": current_hash,
                }.items()
                if value is not None
            },
        )
        return _page_items(payload)

    async def list_session_children(
        self,
        db: Any,
        user_id: uuid.UUID,
        parent_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
        current_hash: str | None = None,
    ) -> Any:
        payload = await _http.get(
            _P["sessions_children"],
            label="sessions.children",
            user_id=user_id,
            parent_id=parent_id,
            params={
                key: value
                for key, value in {
                    "offset": offset,
                    "limit": limit,
                    "current_hash": current_hash,
                }.items()
                if value is not None
            },
        )
        return _page_items(payload)

    async def list_devices(
        self,
        db: Any,
        user_id: uuid.UUID,
        *,
        offset: int = 0,
        limit: int = 50,
        current_hash: str | None = None,
    ) -> Any:
        payload = await _http.get(
            _P["sessions_devices"],
            label="sessions.devices",
            user_id=user_id,
            params={
                key: value
                for key, value in {
                    "offset": offset,
                    "limit": limit,
                    "current_hash": current_hash,
                }.items()
                if value is not None
            },
        )
        return _page_items(payload)

    async def revoke_session(
        self, db: Any, user_id: uuid.UUID, session_id: str
    ) -> bool:
        payload = await _http.delete(
            _P["sessions_revoke"],
            label="sessions.revoke",
            user_id=user_id,
            session_id=session_id,
        )
        return bool(_http.body_of(payload).get("revoked", False))

    async def revoke_other_sessions(
        self, db: Any, user_id: uuid.UUID, *, keep_hash: str | None = None
    ) -> int:
        payload = await _http.post(
            _P["sessions_revoke_others"],
            label="sessions.revoke_others",
            user_id=user_id,
            json={"keep_hash": keep_hash},
        )
        return int(_http.body_of(payload).get("revoked", 0))

    async def revoke_device(self, db: Any, user_id: uuid.UUID, device_id: str) -> int:
        payload = await _http.delete(
            _P["sessions_revoke_device"],
            label="sessions.revoke_device",
            user_id=user_id,
            device_id=device_id,
        )
        return int(_http.body_of(payload).get("revoked", 0))

    async def revoke_other_devices(
        self, db: Any, user_id: uuid.UUID, *, keep_hash: str | None = None
    ) -> int:
        payload = await _http.post(
            _P["sessions_revoke_other_devices"],
            label="sessions.revoke_other_devices",
            user_id=user_id,
            json={"keep_hash": keep_hash},
        )
        return int(_http.body_of(payload).get("revoked", 0))

    async def rename_device(
        self, db: Any, user_id: uuid.UUID, device_id: str, label: str
    ) -> bool:
        payload = await _http.post(
            _P["sessions_rename_device"],
            label="sessions.rename_device",
            user_id=user_id,
            device_id=device_id,
            json={"label": label},
        )
        return bool(_http.body_of(payload).get("renamed", False))


# ─────────────────────────── auth_profile：账户资料 ───────────────────────────


class _AuthProfileImpl:
    """账户展示资料写缝（profiles.active_badge / users.activated_at 在 auth 库）。"""

    async def set_active_badge(
        self, db: Any, user_id: uuid.UUID, badge: dict[str, Any] | None
    ) -> bool:
        payload = await _http.post(
            _P["profile_badge"],
            label="profile.set_active_badge",
            user_id=user_id,
            json={"badge": badge},
        )
        return bool(_http.body_of(payload).get("updated", False))

    async def activate_account(self, db: Any, user_id: uuid.UUID) -> Any:
        payload = await _http.post(
            _P["profile_activate"], label="profile.activate_account", user_id=user_id
        )
        return _http.body_of(payload)


# ─────────────────────────── oauth_store：OAuth 授权 ───────────────────────────


class _OAuthStoreImpl:
    """用户 OAuth 授权记录读写（oauth_grants/oauth_clients 在 auth 库）。"""

    async def list_user_grants(
        self,
        db: Any,
        user_id: uuid.UUID,
        *,
        offset: int = 0,
        limit: int = 50,
        type: int | None = None,
    ) -> Any:
        payload = await _http.get(
            _P["oauth_grants"],
            label="oauth.list_grants",
            user_id=user_id,
            params={
                "offset": offset,
                "limit": limit,
                **({"type": type} if type is not None else {}),
            },
        )
        return _http.body_of(payload).get("rows", [])

    async def count_user_grants(
        self, db: Any, user_id: uuid.UUID, *, type: int | None = None
    ) -> int:
        payload = await _http.get(
            _P["oauth_grants"],
            label="oauth.count_grants",
            user_id=user_id,
            params={"count": 1, **({"type": type} if type is not None else {})},
        )
        return int(_http.body_of(payload).get("count", 0))

    async def update_grant_scopes(
        self, db: Any, user_id: uuid.UUID, client_id: str, scopes: list[str]
    ) -> Any:
        payload = await _http.post(
            _P["oauth_grant_scopes"],
            label="oauth.update_scopes",
            user_id=user_id,
            client_id=client_id,
            json={"scopes": scopes},
        )
        return _http.body_of(payload)

    async def delete_grant(self, db: Any, user_id: uuid.UUID, client_id: str) -> bool:
        payload = await _http.delete(
            _P["oauth_grant_delete"],
            label="oauth.delete_grant",
            user_id=user_id,
            client_id=client_id,
        )
        return bool(_http.body_of(payload).get("deleted", False))


class _ContactVerificationImpl:
    async def verify(self, **payload: Any) -> None:
        result = await _http.post(
            "/auth/internal/messages/contact-verification",
            label="contact.verification",
            json=payload,
        )
        if not _http.is_ok(result) or _http.body_of(result).get("ok") is not True:
            raise BizError(
                CommonErr.INVALID_INPUT, "验证码无效、过期、已使用或发送过于频繁"
            )


# ─────────────────────────── 绑定 ───────────────────────────


def bind_all() -> None:
    """把 service 侧的 auth 域端口实现绑定进 core.ports（幂等）。"""
    from app import ports

    ports.install("contact_verification", _ContactVerificationImpl())
    ports.install("authz", _AuthzImpl())
    ports.install("snapshot", _SnapshotImpl())
    ports.install("audit", _AuditImpl())
    ports.install("users", _UsersImpl())
    ports.install("verify_keys", _VerifyKeysImpl())
    ports.install("chat_identity", _ChatIdentityImpl())
    ports.install("auth_sessions", _AuthSessionsImpl())
    ports.install("auth_profile", _AuthProfileImpl())
    ports.install("oauth_store", _OAuthStoreImpl())


__all__ = ["AuthHttpUnavailable", "bind_all"]
