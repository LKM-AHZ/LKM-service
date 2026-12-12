"""聊天业务面 REST。

聊天消息/房间走 Tinode；本文件只暴露 desktop 需要的身份、邀请、举报与封禁。响应刻意
**不包** ``ApiResp`` 信封（与 ``/stargate`` 兼容面一致）：桌面 ``ApiClient`` 对非信封
JSON 原样返回，少一层解包。

身份读需要 auth 域数据（``tinode_links``/``users``/``profiles``）：**跨仓库只走网络**，
一律经 ``core.ports.chat_identity`` 的 HTTP 缝实现调 auth 的 ``/auth/internal/chat/*``，
不再直连 auth 库、也不 import auth。
"""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import CurrentUser
from app.db.session import get_read_session, get_session
from app.err import BizError, CommonErr
from app.modules.chat import service
from app.modules.chat.schemas import (
    ChatBanRequest,
    ChatPinIn,
    ChatReportRequest,
    GroupIn,
    GroupPatch,
    InviteCreateRequest,
    MemberStateIn,
    MessagesIndexIn,
    MlsDeviceJoinIn,
    ProfileResolveRequest,
    RoomGroupIn,
    TimeoutIn,
    UidResolveRequest,
)
from app.modules.e2ee import register_group_device
from app.ports import chat_identity as chat_identity_port
from app.ports.authz import RequireLevel, get_current_user
from app.ports_http.session import auth_read_session as get_chat_auth_read_session
from app.ports_http.session import auth_write_session as get_chat_auth_session

from app.modules.chat.access import require_chat_access

router = APIRouter(prefix="/chat", tags=["chat"], dependencies=[Depends(require_chat_access)])
admin_router = APIRouter(prefix="/admin/chat", tags=["admin-chat"])


def _json(payload: object) -> JSONResponse:
    return JSONResponse(content=jsonable_encoder(payload))


# 跨仓后不再有 auth 库会话：上面两个依赖产出哨兵，端口实现经 HTTP 缝调 auth。
# 名字保持不变，故既有 ``Depends(get_chat_auth_*)`` 调用点与测试 override 无需改动。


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
            auth,
            tinode_uids=payload.tinode_uids,
            account_ids=payload.account_ids,
            base_url=str(request.base_url),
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
    from app.config import settings
    if settings.chat_transport == "centrifugo":
        from app.modules.chat.realtime import command
        await command("disconnect", {"user": str(user_id),
            "disconnect": {"code": 3503, "reason": "Chat account banned"}})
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


# ── 房间分组 ────────────────────────────────────────────────────────────
@router.get("/groups")
async def list_groups(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> JSONResponse:
    return _json(await service.list_groups(db, cur.id))


@router.post("/groups")
async def create_group(
    payload: GroupIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    return _json(await service.create_group(db, cur.id, payload))


@router.patch("/groups/{group_id}")
async def patch_group(
    group_id: uuid.UUID,
    payload: GroupPatch,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    return _json(await service.patch_group(db, cur.id, group_id, payload))


@router.delete("/groups/{group_id}")
async def delete_group(
    group_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    await service.delete_group(db, cur.id, group_id)
    return _json({"ok": True})


@router.patch("/rooms/{room_id}/group")
async def set_room_group(
    room_id: str,
    payload: RoomGroupIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    await service.set_room_group(db, cur.id, room_id, payload.group_id)
    return _json({"ok": True})


# ── 成员状态 / 禁言 ─────────────────────────────────────────────────────
@router.get("/rooms/{room_id}/members/state")
async def list_member_states(
    room_id: str,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> JSONResponse:
    return _json(await service.list_member_states(db, room_id))


@router.patch("/rooms/{room_id}/members/{account_id}/state")
async def patch_member_state(
    room_id: str,
    account_id: str,
    payload: MemberStateIn,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    return _json(
        await service.patch_member_state(db, room_id, account_id, payload)
    )


@router.delete("/rooms/{room_id}/members/{account_id}/nick")
async def clear_member_nick(
    room_id: str,
    account_id: str,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    return _json(await service.clear_member_nick(db, room_id, account_id))


@router.post("/rooms/{room_id}/members/{account_id}/timeout")
async def set_timeout(
    room_id: str,
    account_id: str,
    payload: TimeoutIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    # LKM 拿不到 Tinode 的房主/管理员位；在接入 Tinode 管理面前只允许平台管理员，
    # 避免任意登录用户禁言他人。
    from app.config import settings
    if cur.role != "admin" and settings.chat_transport != "centrifugo":
        raise BizError(CommonErr.FORBIDDEN, "admin only")
    return _json(
        await service.set_timeout(
            db, room_id, account_id, payload.timeout_until
        )
    )


@router.delete("/rooms/{room_id}/members/{account_id}/timeout")
async def clear_timeout(
    room_id: str,
    account_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    from app.config import settings
    if cur.role != "admin" and settings.chat_transport != "centrifugo":
        raise BizError(CommonErr.FORBIDDEN, "admin only")
    return _json(await service.clear_timeout(db, room_id, account_id))


# ── 置顶消息 ────────────────────────────────────────────────────────────
@router.get("/rooms/{room_id}/pins")
async def list_pins(
    room_id: str,
    include_expired: bool = Query(default=False),
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> JSONResponse:
    return _json(
        await service.list_pins(
            db, room_id, include_expired=include_expired, account_id=_cur.id
        )
    )


@router.post("/rooms/{room_id}/pins")
async def pin_message(
    room_id: str,
    payload: ChatPinIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    return _json(await service.upsert_pin(db, cur.id, room_id, payload))


@router.delete("/rooms/{room_id}/pins/{pin_id}")
async def unpin_message(
    room_id: str,
    pin_id: str,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    return _json(await service.delete_pin(db, room_id, pin_id))


# ── 消息搜索索引 ────────────────────────────────────────────────────────
@router.post("/messages/index")
async def index_messages(
    payload: MessagesIndexIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    indexed = await service.index_messages(db, cur.id, payload.messages)
    return _json({"indexed": indexed})


@router.get("/messages/search")
async def search_messages(
    query: str = Query(..., min_length=1, max_length=200),
    room_ids: list[str] | None = Query(default=None),
    sender: str | None = Query(default=None),
    after: datetime.datetime | None = Query(default=None),
    before: datetime.datetime | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> JSONResponse:
    items, total = await service.search_messages(
        db,
        cur.id,
        query=query,
        room_ids=room_ids,
        sender=sender,
        after=after,
        before=before,
        offset=offset,
        take=take,
    )
    return JSONResponse(
        content=jsonable_encoder(items), headers={"X-Total": str(total)}
    )


# ── 房间 MLS ────────────────────────────────────────────────────────────
@router.post("/rooms/{room_id}/mls/enable")
async def enable_mls(
    room_id: str,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    return _json(await service.enable_mls(db, room_id))


@router.get("/rooms/mls")
async def list_mls_rooms(
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> JSONResponse:
    from app.config import settings
    rows = await service.list_mls_rooms(db)
    if settings.chat_transport == "centrifugo":
        from app.modules.chat.room_service import list_rooms
        visible = {row["topic"] for row in await list_rooms(db, _cur.id)}
        rows = [row for row in rows if row["room_id"] in visible]
    return _json(rows)


@router.get("/rooms/{room_id}/mls")
async def get_mls(
    room_id: str,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> JSONResponse:
    return _json(await service.get_mls(db, room_id))


@router.post("/rooms/{room_id}/devices/me/joined")
async def register_mls_device(
    room_id: str,
    payload: MlsDeviceJoinIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    await register_group_device(
        db,
        account_id=cur.id,
        room_id=room_id,
        device_id=payload.mls_device_id,
        epoch=payload.epoch,
    )
    return _json({"ok": True})


# ── 通话（LiveKit）───────────────────────────────────────────────────────
async def _call_identity(
    cur: CurrentUser, auth: AsyncSession
) -> tuple[str, str]:
    uid = (await chat_identity_port.resolve_uids(auth, [cur.id])).get(cur.id)
    identity = f"usr{uid}" if uid else str(cur.id)
    profiles = await chat_identity_port.profiles_by_user_ids(auth, [cur.id])
    name = identity
    if profiles:
        name = profiles[0]["nickname"] or profiles[0]["username"]
    return identity, name


@router.get("/realtime/{room_id}/join")
async def join_realtime_call(
    room_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
    auth: AsyncSession = Depends(get_chat_auth_read_session),
) -> JSONResponse:
    identity, name = await _call_identity(cur, auth)
    return _json(
        await service.join_call(
            db,
            room_id,
            user_id=cur.id,
            identity=identity,
            name=name,
            is_admin=cur.role == "admin",
        )
    )


@router.get("/realtime/{room_id}/participants")
async def realtime_participants(
    room_id: str,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> JSONResponse:
    return _json(await service.call_participants(db, room_id))


@router.get("/realtime/{room_id}")
async def current_realtime_call(
    room_id: str,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> JSONResponse:
    return _json(await service.current_call(db, room_id))


@router.delete("/realtime/{room_id}")
async def end_realtime_call(
    room_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    await service.require_call_manager(
        db, room_id, cur.id, is_admin=cur.role == "admin"
    )
    await service.end_call(db, room_id)
    return _json({"ok": True})


@router.post("/realtime/{room_id}/mute/{account_id}")
async def mute_participant(
    room_id: str,
    account_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    await service.require_call_manager(
        db, room_id, cur.id, is_admin=cur.role == "admin"
    )
    await service.set_participant_publish(
        db, room_id, account_id, enabled=False
    )
    return _json({"ok": True})


@router.post("/realtime/{room_id}/unmute/{account_id}")
async def unmute_participant(
    room_id: str,
    account_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    await service.require_call_manager(
        db, room_id, cur.id, is_admin=cur.role == "admin"
    )
    await service.set_participant_publish(
        db, room_id, account_id, enabled=True
    )
    return _json({"ok": True})


@router.post("/realtime/{room_id}/kick/{account_id}")
async def kick_participant(
    room_id: str,
    account_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    await service.require_call_manager(
        db, room_id, cur.id, is_admin=cur.role == "admin"
    )
    await service.kick_participant(db, room_id, account_id)
    return _json({"ok": True})


@router.post("/realtime/{room_id}/invite/{account_id}")
async def invite_to_call(
    room_id: str,
    account_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    try:
        invitee_id = uuid.UUID(account_id)
    except ValueError:
        raise BizError(CommonErr.INVALID_INPUT, "invalid account id") from None
    await service.invite_to_call(
        db, room_id, inviter_id=cur.id, invitee_id=invitee_id
    )
    return _json({"ok": True})
