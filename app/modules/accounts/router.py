"""账户增强兼容 REST 面（``/stargate``），裸 JSON + 分页总数放 ``X-Total``。

固定路径（``.../overview``、``.../created``、``.../claim``、``.../other``）必须排在
带 ``{...}`` 的路由之前，否则会被当作实体 id。
"""

from __future__ import annotations

import datetime
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.accounts import service
from app.modules.accounts.models import DevelopApp
from app.modules.accounts.schemas import (
    AffiliationConsumeIn,
    AffiliationCreateIn,
    AffiliationResultIn,
    ContactIn,
    NfcAdminRegisterIn,
    NfcClaimIn,
    NfcTagIn,
    NfcTagUpdate,
    PunishmentCreateIn,
    PunishmentUpdateIn,
    StatusIn,
    VisibilityIn,
)
from core import user_cache
from core.contracts import CurrentUser
from core.db.base import now_iso
from core.db.session import get_read_session, get_session
from core.err import BizError, CommonErr
from core.ports import auth_profile as auth_profile_port
from core.ports import auth_sessions as auth_sessions_port
from core.ports import authz as authz_port
from core.ports import oauth_store as oauth_store_port
from core.ports.audit import new_auth_session
from core.ports.authz import get_current_user, get_optional_user
from core.ports.snapshot import get_user_snapshot_by_username

router = APIRouter()

#: 看板小组件应用目录（``/develop`` 根，独立于 ``/stargate``）。
develop_router = APIRouter(prefix="/develop", tags=["develop"])


async def _auth_read_session() -> AsyncIterator[AsyncSession]:
    sess = await new_auth_session()
    try:
        yield sess
    finally:
        await sess.close()


async def _auth_write_session() -> AsyncIterator[AsyncSession]:
    sess = await new_auth_session()
    try:
        yield sess
        await sess.commit()
    except BaseException:
        await sess.rollback()
        raise
    finally:
        await sess.close()


async def _push_friend_event(
    db: AsyncSession,
    sender_id: uuid.UUID,
    event: str,
    payload: dict[str, Any],
) -> None:
    """向发件人的好友推送实时事件（fail-open：好友查询或推送失败都不影响主流程）。"""
    from app.modules.interaction.friends_service import list_friends
    from app.ws.broker import publish_notification

    try:
        friend_ids = await list_friends(db, sender_id)
    except Exception:
        return
    for friend_id in friend_ids:
        await publish_notification(friend_id, {"event": event, **payload})


def _current_hash(request: Request) -> str | None:
    """当前 access token 的 ``rt_hash`` 声明：精确标识「这条会话就是我现在用的」。

    ``get_current_user`` 已验过同一枚 token，这里只是取 claim；解签失败按无当前会话处理。
    """
    authorization = request.headers.get("authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    try:
        payload = authz_port.decode_access_token(token)
    except Exception:
        return None
    value = payload.get("rt_hash")
    return value if isinstance(value, str) and value else None


def _session_json(row: dict[str, Any], account_id: uuid.UUID) -> dict[str, Any]:
    """端口行 → 桌面 ``SnAuthSession`` 形状（全字段来自 refresh_tokens 真列）。"""
    created = row["created_at"]
    last_used = row.get("last_used_at") or created
    kind = row.get("kind")
    if row.get("client_id"):
        session_type = 1
    elif kind == "api":
        session_type = 3
    else:
        session_type = 0
    return {
        "id": row["id"],
        "label": row.get("label") or row.get("device_name") or kind,
        "last_granted_at": last_used,
        "expired_at": row["expires_at"],
        "audiences": list(row.get("active_roles") or []),
        "scopes": list(row.get("scopes") or []),
        "ip_address": row.get("ip_address"),
        "user_agent": row.get("user_agent"),
        "location": row.get("location"),
        "type": session_type,
        "account_id": str(account_id),
        "parent_id": row.get("parent_id"),
        "created_at": created,
        "updated_at": last_used,
        "deleted_at": row.get("revoked_at"),
        "is_current": bool(row.get("is_current")),
        "children_count": int(row.get("children_count") or 0),
        "category": row.get("category") or "device",
        "trusted": bool(row.get("trusted")),
        "is_online": bool(row.get("is_online")),
    }


def _device_json(row: dict[str, Any], account_id: uuid.UUID) -> dict[str, Any]:
    return {
        "id": row["id"],
        "device_id": row["device_id"],
        "device_name": row["device_name"],
        "device_label": row.get("device_label"),
        "account_id": str(account_id),
        "platform": int(row.get("platform") or 0),
        "sessions": [
            _session_json(session, account_id) for session in row["sessions"]
        ],
        "is_current": bool(row.get("is_current")),
        "category": row.get("category") or "device",
        "trusted": bool(row.get("trusted")),
        "is_online": bool(row.get("is_online")),
    }


@develop_router.get("/apps/board")
async def develop_board(
    slug: str | None = Query(default=None),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    """桌面账号看板的可用小组件来源应用（只读）。"""
    stmt = select(DevelopApp).order_by(DevelopApp.slug)
    if slug is not None:
        stmt = stmt.where(DevelopApp.slug == slug)
    rows = (await db.scalars(stmt)).all()
    return [
        {
            "id": str(app.id),
            "slug": app.slug,
            "name": app.name,
            "description": app.description,
            "picture": str(app.picture_id) if app.picture_id else None,
            "board_widgets": app.board_widgets,
        }
        for app in rows
    ]


def _activation_payload(
    cur: CurrentUser, *, invite_consumed: bool
) -> dict[str, Any]:
    """激活进度：已验证联系方式或邀请码激活即视为已激活。

    LKM 没有站内测试提供方（桌面「参加测试」指向外部站点），因此 ``tests`` 恒为空；
    ``tests_bypassed`` 只在用户真的消耗过邀请码时为真——这样未激活用户能看到邀请码
    输入区，而不是像旧实现那样被恒定显示为「已免除测试」。
    """
    has_contact = cur.has_verified_contact
    is_activated = (
        has_contact or cur.activated_at is not None or invite_consumed
    )
    return {
        "is_activated": is_activated,
        "tests_enabled": False,
        "tests_bypassed": invite_consumed,
        "require_verified_contact": True,
        "has_verified_contact": has_contact,
        "required_requirement_count": 0 if is_activated else 1,
        "completed_requirement_count": 1 if is_activated else 0,
        "tests": [],
    }


@router.get("/passport/accounts/me/activation/progress")
async def activation_progress(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return _activation_payload(
        cur,
        invite_consumed=await service.activation_invite_consumed(db, cur.id),
    )


@router.post("/passport/tests/activation/recheck")
async def activation_recheck(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return _activation_payload(
        cur,
        invite_consumed=await service.activation_invite_consumed(db, cur.id),
    )


def _page(response: Response, rows: list[dict], total: int) -> list[dict]:
    response.headers["X-Total"] = str(total)
    return rows


def _admin(cur: CurrentUser) -> None:
    if cur.role != "admin":
        raise BizError(CommonErr.FORBIDDEN, "admin only")


def _client_meta(request: Request) -> dict[str, str | None]:
    return {
        "user_agent": request.headers.get("user-agent"),
        "ip_address": request.client.host if request.client else None,
    }


async def _uid_for(
    db: AsyncSession, cur: CurrentUser | None, username: str
) -> uuid.UUID:
    if username in {"me", "self"}:
        if cur is None:
            raise BizError(CommonErr.UNAUTHORIZED, "login required")
        return cur.id
    snapshot = await get_user_snapshot_by_username(db, username=username)
    if snapshot is None:
        raise BizError(CommonErr.NOT_FOUND, "account not found")
    return snapshot.user_id


def _parse_uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise BizError(CommonErr.NOT_FOUND, "not found") from None


# ── 徽章清单 ─────────────────────────────────────────────────────────
@router.get("/.well-known/badges")
async def badges_manifest() -> dict[str, Any]:
    return {"badges": service.badge_manifest()}


@router.get("/stargate/security/preferences")
async def security_preferences(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return {"mode": await service.get_security_mode(db, cur.id)}


@router.patch("/stargate/security/preferences")
async def update_security_preferences(
    payload: dict[str, Any] = Body(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.set_security_mode(db, cur.id, payload.get("mode"))


# ── 看板 ──────────────────────────────────────────────────────────────
@router.get("/stargate/accounts/me/board")
async def get_my_board(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    return await service.get_board(db, cur.id)


@router.put("/stargate/accounts/me/board")
async def put_my_board(
    request: Request,
    items: list[dict[str, Any]] = Body(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    saved = await service.put_board(db, cur.id, items)
    await service.log_action(
        db, cur.id, "board.update", request_meta=_client_meta(request)
    )
    return saved


@router.get("/stargate/accounts/{username}/board")
async def get_board(
    username: str,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    user_id = await _uid_for(db, cur, username)
    return await service.get_board(db, user_id)


# ── 状态 ──────────────────────────────────────────────────────────────
@router.get("/stargate/accounts/me/statuses")
async def get_my_status(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    status = await service.get_status(db, cur.id)
    if status is None:
        raise BizError(CommonErr.NOT_FOUND, "no status")
    return status


@router.post("/stargate/accounts/me/statuses")
async def create_status(
    request: Request,
    payload: StatusIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    status = await service.set_status(db, cur.id, payload, partial=False)
    await service.log_action(
        db, cur.id, "status.set", request_meta=_client_meta(request)
    )
    await _push_friend_event(
        db,
        cur.id,
        "account.status.updated",
        {"account_id": str(cur.id), "status": status},
    )
    return status


@router.patch("/stargate/accounts/me/statuses")
async def patch_status(
    request: Request,
    payload: StatusIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    status = await service.set_status(db, cur.id, payload, partial=True)
    await service.log_action(
        db, cur.id, "status.update", request_meta=_client_meta(request)
    )
    await _push_friend_event(
        db,
        cur.id,
        "account.status.updated",
        {"account_id": str(cur.id), "status": status},
    )
    return status


@router.delete("/stargate/accounts/me/statuses")
async def delete_status(
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.clear_status(db, cur.id)
    await service.log_action(
        db, cur.id, "status.clear", request_meta=_client_meta(request)
    )
    await _push_friend_event(
        db,
        cur.id,
        "account.status.updated",
        {"account_id": str(cur.id), "status": None},
    )
    return {}


@router.get("/stargate/accounts/{username}/statuses")
async def get_status(
    username: str,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    user_id = await _uid_for(db, cur, username)
    status = await service.get_status(db, user_id)
    if status is None:
        raise BizError(CommonErr.NOT_FOUND, "no status")
    return status


# ── 社会信用 ──────────────────────────────────────────────────────────
@router.get("/stargate/accounts/me/credits")
async def my_credits(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> float:
    return await service.credit_balance(db, cur.id)


@router.get("/stargate/accounts/me/credits/history")
async def my_credit_history(
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    rows, total = await service.credit_history(
        db, cur.id, offset=offset, take=take
    )
    return _page(response, rows, total)


# ── 操作日志 ──────────────────────────────────────────────────────────
@router.get("/stargate/actions")
async def action_logs(
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    action: str | None = Query(default=None, max_length=200),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    rows, total = await service.list_actions(
        db, cur.id, action=action, offset=offset, take=take
    )
    return _page(response, rows, total)


# ── 处罚 ──────────────────────────────────────────────────────────────
@router.get("/stargate/accounts/{username}/punishments/overview")
async def punishment_overview(
    username: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    del cur
    row = await service.punishment_overview(db, username)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "no active punishment")
    return row


@router.get("/stargate/accounts/{username}/punishments")
async def list_punishments(
    username: str,
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    del cur
    rows, total = await service.list_punishments(
        db, username, offset=offset, take=take
    )
    return _page(response, rows, total)


@router.get("/stargate/admin/accounts/punishments/created")
async def created_punishments(
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    _admin(cur)
    rows, total = await service.created_punishments(
        db, cur.id, offset=offset, take=take
    )
    return _page(response, rows, total)


@router.post("/stargate/admin/accounts/{username}/punishments")
async def create_punishment(
    username: str,
    payload: PunishmentCreateIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _admin(cur)
    return await service.create_punishment(db, username, cur, payload)


@router.patch("/stargate/admin/accounts/{username}/punishments/{punishment_id}")
async def update_punishment(
    username: str,
    punishment_id: uuid.UUID,
    payload: PunishmentUpdateIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _admin(cur)
    return await service.update_punishment(db, username, punishment_id, payload)


@router.delete("/stargate/admin/accounts/{username}/punishments/{punishment_id}")
async def delete_punishment(
    username: str,
    punishment_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _admin(cur)
    await service.delete_punishment(db, username, punishment_id, cur)
    return {}


# ── 从属咒语 ──────────────────────────────────────────────────────────
@router.get("/stargate/affiliations")
async def list_affiliations(
    response: Response,
    order: str = Query(default="date", pattern="^(date|usage)$"),
    desc: bool = Query(default=False),
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    rows, total = await service.list_affiliations(
        db, cur.id, order=order, desc=desc, offset=offset, take=take
    )
    return _page(response, rows, total)


@router.post("/stargate/affiliations")
async def create_affiliation(
    payload: AffiliationCreateIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _admin(cur)
    return await service.create_affiliation(db, cur.id, payload)


@router.post("/stargate/affiliations/purchase")
async def purchase_affiliation(
    cur: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    del cur
    raise BizError(CommonErr.BAD_REQUEST, "积分购买邀请暂未开放")


@router.post("/stargate/affiliations/registration-invites/consume")
async def consume_invite(
    payload: AffiliationConsumeIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
    auth: AsyncSession = Depends(_auth_write_session),
) -> dict[str, Any]:
    result = await service.consume_invite(db, cur.id, payload.spell)
    # 邀请码按 SDK 契约就是「激活账号」；激活时刻落 auth 权威库并失效展示快照。
    activated_at = await auth_profile_port.activate_account(auth, cur.id)
    await auth.commit()
    await user_cache.invalidate_user_snap(cur.id)
    return {
        **result,
        "is_activated": True,
        "activated_at": activated_at,
    }


@router.get("/stargate/affiliations/{spell_id}/results")
async def list_affiliation_results(
    spell_id: str,
    response: Response,
    desc: bool = Query(default=False),
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    del cur
    rows, total = await service.list_affiliation_results(
        db, _parse_uuid(spell_id), desc=desc, offset=offset, take=take
    )
    return _page(response, rows, total)


@router.post("/stargate/affiliations/{spell}/results")
async def record_affiliation_result(
    spell: str,
    payload: AffiliationResultIn,
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.record_affiliation_result(
        db, spell, payload.resource_identifier
    )


@router.get("/stargate/affiliations/{spell_id}")
async def get_affiliation(
    spell_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    del cur
    return await service.get_affiliation(db, _parse_uuid(spell_id))


@router.delete("/stargate/affiliations/{spell_id}")
async def delete_affiliation(
    spell_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _admin(cur)
    await service.delete_affiliation(db, _parse_uuid(spell_id), cur)
    return {}


# ── 联系人 ────────────────────────────────────────────────────────────
@router.get("/stargate/contacts")
async def list_contacts(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    return await service.list_contacts(db, cur)


@router.post("/stargate/contacts")
async def add_contact(
    payload: ContactIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.add_contact(db, cur, payload)


@router.post("/stargate/contacts/{contact_id}/verify")
async def verify_contact(
    contact_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.update_contact(db, cur, contact_id, mark_verified=True)
    return {}


@router.post("/stargate/contacts/{contact_id}/primary")
async def primary_contact(
    contact_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.update_contact(db, cur, contact_id, make_primary=True)
    return {}


@router.post("/stargate/contacts/{contact_id}/public")
async def make_contact_public(
    contact_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.update_contact(db, cur, contact_id, public=True)
    return {}


@router.delete("/stargate/contacts/{contact_id}/public")
async def make_contact_private(
    contact_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.update_contact(db, cur, contact_id, public=False)
    return {}


@router.delete("/stargate/contacts/{contact_id}")
async def delete_contact(
    contact_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.delete_contact(db, cur, contact_id)
    return {}


# ── 连接 ──────────────────────────────────────────────────────────────
@router.get("/stargate/connections")
async def list_connections(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    return await service.list_connections(db, cur)


@router.get("/stargate/accounts/{username}/connections")
async def public_connections(
    username: str,
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    return await service.public_connections(db, username)


@router.post("/stargate/connections/{connection_id}/visibility")
async def connection_visibility(
    connection_id: uuid.UUID,
    payload: VisibilityIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.set_connection_visibility(
        db, cur, connection_id, is_public=payload.is_public
    )
    return {}


@router.delete("/stargate/connections/{connection_id}")
async def delete_connection(
    connection_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.delete_connection(db, cur, connection_id)
    return {}


# ── NFC 护照 ──────────────────────────────────────────────────────────
@router.get("/stargate/nfc/tags")
async def list_tags(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    return await service.list_my_tags(db, cur.id)


@router.post("/stargate/nfc/tags")
async def register_tag(
    payload: NfcTagIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.register_tag(db, cur.id, payload)


@router.post("/stargate/nfc/tags/claim")
async def claim_tag(
    payload: NfcClaimIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.claim_tag(db, cur.id, payload.uid, payload.record_id)
    return {}


@router.get("/stargate/nfc/tags/{tag_id}")
async def scan_tag(
    tag_id: str,
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    del cur
    return await service.scan_tag(db, tag_id, str(request.base_url))


@router.patch("/stargate/nfc/tags/{tag_id}")
async def update_tag(
    tag_id: str,
    payload: NfcTagUpdate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.update_tag(db, cur.id, tag_id, payload)


@router.post("/stargate/nfc/tags/{tag_id}/lock")
async def lock_tag(
    tag_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.lock_tag(db, cur.id, tag_id)
    return {}


@router.delete("/stargate/nfc/tags/{tag_id}")
async def delete_tag(
    tag_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.delete_tag(db, cur.id, tag_id)
    return {}


@router.get("/stargate/nfc")
async def scan_by_params(
    request: Request,
    uid: str | None = Query(default=None),
    tag: str | None = Query(default=None),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    del cur
    value = uid or tag
    if not value:
        raise BizError(CommonErr.INVALID_INPUT, "uid required")
    return await service.scan_by_uid(db, value, str(request.base_url))


@router.post("/stargate/admin/nfc/tags")
async def admin_register_tag(
    payload: NfcAdminRegisterIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _admin(cur)
    return await service.admin_register_tag(db, cur, payload)


# ── 徽章 ──────────────────────────────────────────────────────────────
@router.get("/stargate/accounts/{username}/badges")
async def account_badges(
    username: str,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    user_id = await _uid_for(db, cur, username)
    return await service.account_badges(db, user_id)


@router.post("/stargate/accounts/me/badges/{badge_id}/active")
async def activate_badge(
    badge_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
    auth: AsyncSession = Depends(_auth_write_session),
) -> dict[str, Any]:
    """选用展示徽章：只能选已按等级获得的里程碑，落 auth profile 并失效快照。"""
    badge = await service.earned_badge(db, cur.id, badge_id)
    if badge is None:
        raise BizError(CommonErr.NOT_FOUND, "badge not earned")
    # JSON 列不接受 datetime：统一编码成 ISO 字符串（也是 SDK 解析的形状）。
    badge = jsonable_encoder({**badge, "activated_at": now_iso()})
    if not await auth_profile_port.set_active_badge(auth, cur.id, badge):
        raise BizError(CommonErr.NOT_FOUND, "profile not found")
    # 快照缓存是展示真值的读面：先落库再失效，否则读侧会继续吐旧徽章。
    await auth.commit()
    await user_cache.invalidate_user_snap(cur.id)
    return badge


# ── 启动页素材兼容面 ──────────────────────────────────────────────────
@router.get("/stargate/landing")
async def landing_assets(
    _cur: CurrentUser | None = Depends(get_optional_user),
) -> dict[str, Any]:
    """桌面启动页素材下发。

    LKM 没有云端运营素材的数据源，返回空 ``assets`` 让桌面用内置素材；
    以后接入运营配置时在这里补 ``{id,url,orientation,...}`` 列表。
    """
    return {"assets": []}


# ── 账号时间线 ────────────────────────────────────────────────────────
def _timeline_service_item(
    source_id: uuid.UUID,
    created_at: datetime.datetime,
    *,
    event_type: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """``SnAccountTimelineItem`` 的 ``event_type=2`` 形状（上游 service event）。"""
    return {
        "id": f"service:{source_id}",
        "created_at": created_at,
        "event_type": 2,
        "activity": None,
        "status": None,
        "event": {
            "id": str(source_id),
            "created_at": created_at,
            "event_type": event_type,
            "source": "pulsar",
            "payload": payload,
        },
    }


@router.get("/stargate/accounts/{username}/timeline")
async def account_timeline(
    username: str,
    request: Request,
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    """账号公开时间线。

    基础源是 activity 会话（``event_type=1``，正在播放/收听）。客户端声明
    ``X-Client-Capabilities: timeline.service-events`` 时再并入服务事件
    （``event_type=2``）：工作评价与公开清单里的作品状态。上游 Solian 有独立
    的 ``account_timeline_events`` 表；LKM 暂从 activity 行派生，不新增写路径。
    """
    from app.modules.activity.models import (
        ActivityCollection,
        ActivityCollectionItem,
        ActivityReview,
        ActivitySession,
    )
    from app.modules.activity.service import session_json

    user_id = await _uid_for(db, cur, username)
    include_events = "timeline.service-events" in request.headers.get(
        "X-Client-Capabilities", ""
    )
    # 多源合并后全局排序，每个源取到 offset+take 即可覆盖切片所需的 top-N。
    window = offset + take
    items: list[dict[str, Any]] = []
    total = 0

    session_where = ActivitySession.account_id == user_id
    total += (
        await db.scalar(
            select(func.count()).select_from(ActivitySession).where(
                session_where
            )
        )
        or 0
    )
    session_rows = (
        await db.scalars(
            select(ActivitySession)
            .where(session_where)
            .order_by(ActivitySession.started_at.desc())
            .limit(window)
        )
    ).all()
    items.extend(
        {
            "id": str(row.id),
            "created_at": row.started_at,
            "event_type": 1,
            "activity": session_json(row),
            "status": None,
            "event": None,
        }
        for row in session_rows
    )

    if include_events:
        review_where = ActivityReview.account_id == user_id
        total += (
            await db.scalar(
                select(func.count()).select_from(ActivityReview).where(
                    review_where
                )
            )
            or 0
        )
        review_rows = (
            await db.scalars(
                select(ActivityReview)
                .where(review_where)
                .order_by(ActivityReview.updated_at.desc())
                .limit(window)
            )
        ).all()
        items.extend(
            _timeline_service_item(
                row.id,
                row.updated_at,
                event_type="work.reviewed",
                payload={
                    "catalog_id": row.catalog_id,
                    "rating": row.rating,
                    "body": row.body,
                },
            )
            for row in review_rows
        )

        # 只取公开清单：时间线对他人可见，私有清单的观看状态不外泄。
        status_where = (
            ActivityCollection.account_id == user_id,
            ActivityCollection.is_public.is_(True),
            ActivityCollectionItem.status.is_not(None),
            ActivityCollectionItem.catalog_id.is_not(None),
        )
        total += (
            await db.scalar(
                select(func.count())
                .select_from(ActivityCollectionItem)
                .join(
                    ActivityCollection,
                    ActivityCollection.id
                    == ActivityCollectionItem.collection_id,
                )
                .where(*status_where)
            )
            or 0
        )
        status_rows = (
            await db.scalars(
                select(ActivityCollectionItem)
                .join(
                    ActivityCollection,
                    ActivityCollection.id
                    == ActivityCollectionItem.collection_id,
                )
                .where(*status_where)
                .order_by(ActivityCollectionItem.updated_at.desc())
                .limit(window)
            )
        ).all()
        items.extend(
            _timeline_service_item(
                row.id,
                row.updated_at,
                event_type="work.status_updated",
                payload={
                    "catalog_id": row.catalog_id,
                    "status": row.status,
                },
            )
            for row in status_rows
        )

    items.sort(key=lambda item: item["created_at"], reverse=True)
    response.headers["X-Total"] = str(total)
    return items[offset : offset + take]


# ── 设备 / 会话 / 授权应用（会话读 auth 库 refresh_tokens）─────────────
@router.get("/stargate/sessions")
async def sessions(
    request: Request,
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    type: int | None = Query(default=None),
    clientId: str | None = Query(default=None),
    includeChildren: bool | None = Query(default=None),
    cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(_auth_read_session),
) -> list[dict[str, Any]]:
    rows, total = await auth_sessions_port.list_sessions(
        auth,
        cur.id,
        offset=offset,
        limit=take,
        type=type,
        client_id=clientId,
        include_children=includeChildren is not False,
        current_hash=_current_hash(request),
    )
    response.headers["X-Total"] = str(total)
    return [_session_json(row, cur.id) for row in rows]


@router.get("/stargate/sessions/{session_id}/children")
async def session_children(
    session_id: str,
    request: Request,
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(_auth_read_session),
) -> list[dict[str, Any]]:
    rows, total = await auth_sessions_port.list_session_children(
        auth,
        cur.id,
        session_id,
        offset=offset,
        limit=take,
        current_hash=_current_hash(request),
    )
    response.headers["X-Total"] = str(total)
    return [_session_json(row, cur.id) for row in rows]


@router.delete("/stargate/sessions/other")
async def revoke_other_sessions(
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(_auth_write_session),
) -> dict[str, Any]:
    revoked = await auth_sessions_port.revoke_other_sessions(
        auth, cur.id, keep_hash=_current_hash(request)
    )
    return {"revoked": revoked}


@router.delete("/stargate/sessions/{session_id}")
async def revoke_session(
    session_id: str,
    cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(_auth_write_session),
) -> dict[str, Any]:
    revoked = await auth_sessions_port.revoke_session(auth, cur.id, session_id)
    return {"revoked": revoked}


@router.get("/stargate/devices")
async def devices(
    request: Request,
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(_auth_read_session),
) -> list[dict[str, Any]]:
    rows, total = await auth_sessions_port.list_devices(
        auth,
        cur.id,
        offset=offset,
        limit=take,
        current_hash=_current_hash(request),
    )
    response.headers["X-Total"] = str(total)
    return [_device_json(row, cur.id) for row in rows]


@router.delete("/stargate/devices/other")
async def revoke_other_devices(
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(_auth_write_session),
) -> dict[str, Any]:
    revoked = await auth_sessions_port.revoke_other_devices(
        auth, cur.id, keep_hash=_current_hash(request)
    )
    return {"revoked": revoked}


@router.patch("/stargate/devices/{device_id}/label")
async def update_device_label(
    device_id: str,
    label: str = Body(...),
    cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(_auth_write_session),
) -> dict[str, Any]:
    updated = await auth_sessions_port.rename_device(auth, cur.id, device_id, label)
    if not updated:
        raise BizError(CommonErr.NOT_FOUND, "device not found")
    return {"device_id": device_id, "label": label}


@router.delete("/stargate/devices/{device_id}")
async def revoke_device(
    device_id: str,
    cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(_auth_write_session),
) -> dict[str, Any]:
    revoked = await auth_sessions_port.revoke_device(auth, cur.id, device_id)
    return {"revoked": revoked}


def _authorized_app_json(row: dict[str, Any]) -> dict[str, Any]:
    """OAuthGrant+OAuthClient → Solar ``AuthorizedApp`` 形状（SDK 字段 + 任务要求字段）。"""
    client_id = row["client_id"]
    return {
        "id": client_id,
        # 授权记录都来自 OAuth 授权码流程（Oidc = 0）
        "type": 0,
        "app_id": client_id,
        "app_slug": client_id,
        "app_name": row["name"],
        "app_description": row["description"],
        "name": row["name"],
        "description": row["description"],
        "website": row["website"],
        # 图标是业务库 files 的裸 uuid（授权客户端管理面写入）；只回引用 id，
        # 桌面用 LKM 的 preview 端点加载。
        "picture": (
            {"id": str(row["picture_id"])}
            if row.get("picture_id")
            else None
        ),
        "background": None,
        "scopes": row["scopes"],
        "last_authorized_at": row["created_at"],
        "last_used_at": row["updated_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _grant_scopes(payload: dict[str, Any]) -> list[str]:
    scopes = payload.get("scopes")
    if not isinstance(scopes, list) or not all(
        isinstance(item, str) for item in scopes
    ):
        raise BizError(CommonErr.BAD_REQUEST, "scopes must be a list of strings")
    return list(dict.fromkeys(scopes))


@router.get("/stargate/authorized-apps")
async def authorized_apps(
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    type: int | None = Query(default=None),
    cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(_auth_read_session),
) -> list[dict[str, Any]]:
    del type  # 授权记录只有 Oidc 一类，暂无 AppConnect 记录可过滤
    rows = await oauth_store_port.list_user_grants(
        auth, cur.id, offset=offset, limit=take
    )
    total = await oauth_store_port.count_user_grants(auth, cur.id)
    response.headers["X-Total"] = str(total)
    return [_authorized_app_json(row) for row in rows]


@router.post("/stargate/authorized-apps/{app_id}/scopes")
async def authorize_app_scopes(
    app_id: str,
    payload: dict[str, Any] = Body(...),
    cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(_auth_write_session),
) -> dict[str, Any]:
    scopes = _grant_scopes(payload)
    updated = await oauth_store_port.update_grant_scopes(
        auth, cur.id, app_id, scopes
    )
    if updated is None:
        raise BizError(CommonErr.NOT_FOUND, "authorized app not found")
    return {"id": app_id, "scopes": updated["scopes"]}


@router.delete("/stargate/authorized-apps/{app_id}")
async def deauthorize_app(
    app_id: str,
    cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(_auth_write_session),
) -> dict[str, Any]:
    removed = await oauth_store_port.delete_grant(auth, cur.id, app_id)
    if not removed:
        raise BizError(CommonErr.NOT_FOUND, "authorized app not found")
    return {"revoked": True}
