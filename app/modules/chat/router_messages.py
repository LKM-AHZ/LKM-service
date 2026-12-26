"""Authoritative chat REST; all reads use primary to preserve read-after-write."""

import hmac
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.contracts import CurrentUser
from app.db.session import get_session
from app.err import BizError, CommonErr
from app.modules.chat import message_service as messages
from app.modules.chat import presence
from app.modules.chat import room_service as rooms
from app.modules.chat.models import ChatMember, ChatMessage, ChatReadCursor
from app.modules.chat.realtime import enqueue_realtime
from app.modules.chat.schemas import (
    AnnouncementIn,
    ChatPlaceholderIn,
    ChatReadIn,
    ChatRoomIn,
    ChatRoomPatch,
    ChatSendIn,
    ChatSubscribeIn,
    ChatSyncIn,
    MemberRoleIn,
    MuteAllIn,
)
from app.modules.chat.subscription import subscription_token
from app.ports.authz import get_current_user
from app.secrets import reveal

router = APIRouter(prefix="/chat", tags=["chat-messages"])


def response(value: object) -> JSONResponse:
    return JSONResponse(jsonable_encoder(value))


@router.get("/rooms")
async def list_rooms(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    await messages.identity(cur.id)
    return response(await rooms.list_rooms(db, cur.id))


# 必须声明在 ``/rooms/{room_id}`` 之前：否则 ``search`` 会被当成房间 id。
@router.get("/rooms/search")
async def search_rooms(
    query: str = Query(min_length=1, max_length=100),
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=50),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    uid = await messages.identity(cur.id)
    items, total = await rooms.search_public_rooms(
        db, query=query, self_uid=uid, offset=offset, take=take
    )
    return JSONResponse(jsonable_encoder(items), headers={"X-Total": str(total)})


@router.post("/rooms")
async def create_room(
    body: ChatRoomIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    if len(json.dumps(body.public).encode()) > 16384:
        raise BizError(CommonErr.INVALID_INPUT)
    return response(
        rooms.room_json(
            await rooms.create_room(
                db, cur.id, public=body.public, peer_id=body.peer_id
            )
        )
    )


@router.get("/rooms/{room_id}")
async def get_room(
    room_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    room, _ = await messages.require_member(
        db, room_id, await messages.identity(cur.id)
    )
    return response(rooms.room_json(room))


@router.patch("/rooms/{room_id}")
async def patch_room(
    room_id: str,
    body: ChatRoomPatch,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    room, member = await messages.require_member(
        db, room_id, await messages.identity(cur.id), lock=True
    )
    if member.role not in {"owner", "admin"}:
        raise BizError(CommonErr.FORBIDDEN)
    if len(json.dumps(body.public).encode()) > 16384:
        raise BizError(CommonErr.INVALID_INPUT)
    room.public = {**room.public, **body.public}
    room.is_public = room.public.get("is_public") is True
    await enqueue_realtime(
        db, room_id=room_id, event="room", payload={"action": "updated"}
    )
    return response(rooms.room_json(room))


@router.post("/rooms/{room_id}/join")
async def join_room(
    room_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    return response(rooms.room_json(await rooms.join_room(db, room_id, cur.id)))


@router.get("/rooms/{room_id}/members")
async def members(
    room_id: str,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=100, ge=1, le=500),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    await messages.require_member(db, room_id, await messages.identity(cur.id))
    # 分页必须落在服务端：一次性返回全量会让大群的成员列表退化成 O(N) 响应体，
    # 客户端按 take 翻页时也会因为拿不到 X-Total 而无法判断是否还有下一页。
    total = await rooms.member_count(db, room_id)
    rows = list(
        (
            await db.execute(
                select(ChatMember, ChatReadCursor.read_seq, ChatMessage.created_at)
                .outerjoin(
                    ChatReadCursor,
                    (ChatReadCursor.room_id == ChatMember.room_id)
                    & (ChatReadCursor.account_id == ChatMember.account_id),
                )
                .outerjoin(
                    ChatMessage,
                    (ChatMessage.room_id == ChatMember.room_id)
                    & (ChatMessage.seq == ChatReadCursor.read_seq),
                )
                .where(ChatMember.room_id == room_id, ChatMember.left_at.is_(None))
                .order_by(ChatMember.joined_at, ChatMember.account_id)
                .offset(offset)
                .limit(take)
            )
        ).all()
    )
    online = await presence.online_users([str(member.user_id) for member, _, _ in rows])
    return JSONResponse(
        jsonable_encoder(
            [
                {
                    "user": member.account_id,
                    "role": member.role,
                    "read": seq or 0,
                    "read_at": stamp.isoformat() if stamp else None,
                    "online": str(member.user_id) in online,
                    "created_at": member.joined_at.isoformat(),
                }
                for member, seq, stamp in rows
            ]
        ),
        headers={"X-Total": str(total)},
    )


@router.put("/rooms/{room_id}/members/{account_id}")
async def add_member(
    room_id: str,
    account_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    await rooms.set_member(
        db, room_id, await messages.identity(cur.id), account_id, remove=False
    )
    return response({"ok": True})


@router.delete("/rooms/{room_id}/members/{account_id}")
async def remove_member(
    room_id: str,
    account_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    await rooms.set_member(
        db, room_id, await messages.identity(cur.id), account_id, remove=True
    )
    return response({"ok": True})


@router.patch("/rooms/{room_id}/members/{account_id}/role")
async def set_member_role(
    room_id: str,
    account_id: str,
    body: MemberRoleIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    member = await rooms.set_member_role(
        db, room_id, await messages.identity(cur.id), account_id, body.role
    )
    return response({"user": member.account_id, "role": member.role})


@router.post("/rooms/{room_id}/members/{account_id}/transfer")
async def transfer_ownership(
    room_id: str,
    account_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    room = await rooms.transfer_ownership(
        db, room_id, await messages.identity(cur.id), account_id
    )
    return response(rooms.room_json(room))


@router.put("/rooms/{room_id}/announcement")
async def set_announcement(
    room_id: str,
    body: AnnouncementIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    room = await rooms.set_announcement(
        db, room_id, await messages.identity(cur.id), body.announcement
    )
    return response(rooms.room_json(room))


@router.put("/rooms/{room_id}/mute-all")
async def set_mute_all(
    room_id: str,
    body: MuteAllIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    room = await rooms.set_mute_all(
        db, room_id, await messages.identity(cur.id), enabled=body.enabled
    )
    return response(rooms.room_json(room))


@router.post("/rooms/{room_id}/subscription-token")
async def subscribe(
    room_id: str,
    body: ChatSubscribeIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    return response(
        await subscription_token(
            db, room_id=room_id, user_id=cur.id, client_id=body.client_id
        )
    )


@router.post("/rooms/{room_id}/messages")
async def send(
    room_id: str,
    body: ChatSendIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    row = await messages.send_message(
        db,
        room_id=room_id,
        sender_id=await messages.identity(cur.id),
        **body.model_dump(),
    )
    return response(messages.message_json(row))


@router.post("/rooms/{room_id}/messages/placeholder")
async def create_placeholder(
    room_id: str,
    body: ChatPlaceholderIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    row = await messages.create_placeholder(
        db, room_id=room_id, sender_id=await messages.identity(cur.id), kind=body.kind
    )
    return response(messages.message_json(row))


@router.get("/rooms/{room_id}/messages")
async def history(
    room_id: str,
    before_seq: int | None = Query(None, ge=1),
    after_seq: int | None = Query(None, ge=0),
    limit: int = Query(100, ge=1, le=500),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    uid = await messages.identity(cur.id)
    rows = await messages.list_messages(
        db,
        room_id=room_id,
        account_id=uid,
        before_seq=before_seq,
        after_seq=after_seq,
        limit=limit,
    )
    return response([messages.message_json(row, uid) for row in rows])


@router.get("/messages/{message_id}")
async def get_message(
    message_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    row = await db.get(ChatMessage, message_id)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND)
    await messages.require_member(db, row.room_id, await messages.identity(cur.id))
    return response(messages.message_json(row, await messages.identity(cur.id)))


@router.post("/sync")
async def sync(
    body: ChatSyncIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    return response(
        await messages.sync_rooms(
            db, account_id=await messages.identity(cur.id), cursors=body.cursors
        )
    )


@router.post("/rooms/{room_id}/read")
async def read(
    room_id: str,
    body: ChatReadIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    return response(
        {
            "seq": await messages.mark_read(
                db,
                room_id=room_id,
                account_id=await messages.identity(cur.id),
                seq=body.seq,
            )
        }
    )


@router.post("/messages/{message_id}/recall")
async def recall(
    message_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    row = await db.get(ChatMessage, message_id)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND)
    return response(
        messages.message_json(
            await messages.recall_message(
                db,
                room_id=row.room_id,
                message_id=message_id,
                actor_id=await messages.identity(cur.id),
            )
        )
    )


@router.post("/rooms/{room_id}/typing")
async def typing(
    room_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    uid = await messages.identity(cur.id)
    await messages.require_member(db, room_id, uid)
    # Ephemeral, not outbox-backed: stale typing must not replay on recovery.
    from app.modules.chat.realtime import publish

    await publish(room_id, "typing", {"account_id": uid})
    return response({"ok": True})


@router.post("/presence/heartbeat")
async def heartbeat(
    body: ChatSubscribeIn, cur: CurrentUser = Depends(get_current_user)
) -> JSONResponse:
    await messages.identity(cur.id)
    owned = await presence.connections(str(cur.id))
    if body.client_id not in owned:
        raise BizError(CommonErr.FORBIDDEN)
    await presence.on_connect(str(cur.id), body.client_id)
    return response({"ok": True})


@router.post("/realtime/webhook")
async def webhook(request: Request) -> JSONResponse:
    secret = reveal(settings.centrifugo_webhook_secret)
    supplied = request.headers.get("X-Chat-Webhook-Secret", "")
    if not secret or not hmac.compare_digest(secret, supplied):
        raise HTTPException(401, "Unauthorized")
    body = await request.json()
    try:
        user_id = str(uuid.UUID(body["user"]))
        conn_id = str(body["client"])
        if not conn_id or len(conn_id) > 128:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "Invalid presence event") from None
    if body.get("event") == "disconnect":
        await presence.on_disconnect(user_id, conn_id)
    elif body.get("event") in {"connect", "heartbeat"}:
        await presence.on_connect(user_id, conn_id)
    else:
        raise HTTPException(400, "Unsupported presence event")
    return response({"result": {}})


@router.delete("/rooms/{room_id}")
async def delete_room(
    room_id: str,
    hard: bool = False,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> JSONResponse:
    uid = await messages.identity(cur.id)
    room, member = await messages.require_member(db, room_id, uid, lock=True)
    if hard:
        if member.role != "owner":
            raise BizError(CommonErr.FORBIDDEN)
        from app.db.base import now_iso

        room.deleted_at = now_iso()
        for target in (
            await db.scalars(
                select(ChatMember).where(
                    ChatMember.room_id == room_id, ChatMember.left_at.is_(None)
                )
            )
        ).all():
            target.left_at = room.deleted_at
            await enqueue_realtime(
                db,
                room_id=room_id,
                event="revoke",
                payload={"user_id": str(target.user_id)},
            )
    else:
        await rooms.set_member(db, room_id, uid, uid, remove=True)
    return response({"ok": True})
