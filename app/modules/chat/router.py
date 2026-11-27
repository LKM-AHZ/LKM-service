"""聊天业务面 REST。

聊天消息/房间走 Tinode；本文件只暴露 desktop 需要的身份、邀请、举报与封禁。响应刻意
**不包** ``ApiResp`` 信封（与 ``/stargate`` 兼容面一致）：桌面 ``ApiClient`` 对非信封
JSON 原样返回，少一层解包。

身份读需要 auth 库会话（``tinode_links``/``users``/``profiles``），与 admin 数据面同一
做法：经 ``core.ports.audit.new_auth_session`` 开只读会话，绝不直接 import auth。
"""

from __future__ import annotations

import datetime
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat import service
from app.modules.chat.schemas import (
    ChatBanRequest,
    ChatReportRequest,
    InviteCreateRequest,
    ProfileResolveRequest,
    UidResolveRequest,
)
from core.contracts import CurrentUser
from core.db.session import get_read_session, get_session
from core.err import BizError, CommonErr
from core.ports import chat_identity as chat_identity_port
from core.ports.audit import new_auth_session
from core.ports.authz import RequireLevel, get_current_user

router = APIRouter(prefix="/chat", tags=["chat"])
admin_router = APIRouter(prefix="/admin/chat", tags=["admin-chat"])


def _json(payload: object) -> JSONResponse:
    return JSONResponse(content=jsonable_encoder(payload))


async def get_chat_auth_read_session() -> AsyncIterator[AsyncSession]:
    """聊天身份读的 auth 库只读会话（测试由 conftest 覆盖到 ``auth_db``）。"""
    sess = await new_auth_session()
    try:
        yield sess
    finally:
        await sess.close()


async def get_chat_auth_session() -> AsyncIterator[AsyncSession]:
    """后台写聊天封禁用的 auth 库会话：正常返回后提交，异常回滚。"""
    sess = await new_auth_session()
    try:
        yield sess
        await sess.commit()
    except BaseException:
        await sess.rollback()
        raise
    finally:
        await sess.close()


# ── 身份 ────────────────────────────────────────────────────────────────
@router.get("/users/search")
async def search_users(
    request: Request,
    query: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=20, ge=1, le=50),
    _cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(get_chat_auth_read_session),
) -> JSONResponse:
    rows = await service.search_users(
        auth, query, base_url=str(request.base_url), limit=limit
    )
    return _json(rows)


@router.post("/uids/resolve")
async def resolve_uids(
    payload: UidResolveRequest,
    _cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(get_chat_auth_read_session),
) -> JSONResponse:
    return _json(await service.resolve_uids(auth, payload.account_ids))


@router.post("/profiles/resolve")
async def resolve_profiles(
    request: Request,
    payload: ProfileResolveRequest,
    _cur: CurrentUser = Depends(get_current_user),
    auth: AsyncSession = Depends(get_chat_auth_read_session),
) -> JSONResponse:
    return _json(
        await service.resolve_profiles(
            auth, payload.tinode_uids, base_url=str(request.base_url)
        )
    )


# ── 邀请审批 ────────────────────────────────────────────────────────────
@router.get("/invites")
async def list_invites(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
    auth: AsyncSession = Depends(get_chat_auth_read_session),
) -> JSONResponse:
    return _json(await service.list_invites(db, auth, cur.id))


@router.post("/invites")
async def create_invite(
    payload: InviteCreateRequest,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
    auth: AsyncSession = Depends(get_chat_auth_read_session),
) -> JSONResponse:
    return _json(await service.create_invite(db, auth, cur.id, payload))


@router.post("/rooms/{room_id}/invites/accept")
async def accept_invite(
    room_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    return _json(
        await service.respond_invite(db, cur.id, room_id, accept=True)
    )


@router.post("/rooms/{room_id}/invites/decline")
async def decline_invite(
    room_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    return _json(
        await service.respond_invite(db, cur.id, room_id, accept=False)
    )


# ── 治理 ────────────────────────────────────────────────────────────────
@router.post("/reports")
async def report_message(
    payload: ChatReportRequest,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
    auth: AsyncSession = Depends(get_chat_auth_read_session),
) -> JSONResponse:
    profiles = await chat_identity_port.profiles_by_user_ids(auth, [cur.id])
    reporter_name = (
        (profiles[0]["nickname"] or profiles[0]["username"])
        if profiles
        else str(cur.id)
    )
    return _json(
        await service.report_message(db, cur.id, reporter_name, payload)
    )


@admin_router.get("/bans")
async def list_bans(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    _cur: CurrentUser = RequireLevel("admin"),
    auth: AsyncSession = Depends(get_chat_auth_read_session),
) -> JSONResponse:
    rows, total = await chat_identity_port.list_bans(
        auth, offset=offset, limit=limit
    )
    return JSONResponse(
        content=jsonable_encoder(
            {"items": [service.ban_json(row) for row in rows], "total": total}
        ),
        headers={"X-Total": str(total)},
    )


@admin_router.put("/bans/{user_id}")
async def set_ban(
    user_id: uuid.UUID,
    payload: ChatBanRequest,
    cur: CurrentUser = RequireLevel("admin"),
    auth: AsyncSession = Depends(get_chat_auth_session),
) -> JSONResponse:
    if not await chat_identity_port.profiles_by_user_ids(auth, [user_id]):
        raise BizError(CommonErr.NOT_FOUND, "用户不存在")
    until = payload.until
    if until is not None and until.tzinfo is None:
        until = until.replace(tzinfo=datetime.UTC)
    ban = await chat_identity_port.set_ban(
        auth,
        user_id,
        until=until,
        reason=payload.reason,
        created_by=cur.id,
    )
    return _json(
        {
            "user_id": str(ban.user_id),
            "banned_until": ban.banned_until.isoformat()
            if ban.banned_until
            else None,
            "reason": ban.reason,
        }
    )


@admin_router.delete("/bans/{user_id}")
async def clear_ban(
    user_id: uuid.UUID,
    _cur: CurrentUser = RequireLevel("admin"),
    auth: AsyncSession = Depends(get_chat_auth_session),
) -> JSONResponse:
    return _json({"removed": await chat_identity_port.clear_ban(auth, user_id)})
