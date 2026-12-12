"""聊天业务面：用户搜索、uid 映射、邀请审批、举报、封禁。

聊天消息存业务库，这里只测 LKM 侧的审批/治理面。auth 库行（ChatAccountLink）造在
``auth_db``；业务 HTTP 用 ``auth_seam_realm`` 让鉴权读同一 auth schema。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

import pytest
from auth.models import ChatAccountLink, ChatBan
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.admin.models import Report
from app.modules.chat.models import ChatInvite, ChatMember, ChatMessage, ChatRoom
from tests.conftest import AuthUser, auth_user_uid

UTC = datetime.UTC


@pytest.fixture(autouse=True)
def _chat_outbox_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    """聊天实时事件要求可靠投递：未配消息总线时 ``enqueue_realtime`` 直接 503。

    与普通 outbox 的 fail-open 不同，聊天事件不能静默丢弃，所以这里显式打开总线开关
    （只入 outbox 表，不连真实 broker）。
    """
    from app.config import settings

    monkeypatch.setattr(
        type(settings), "message_bus_enabled", property(lambda self: True)
    )


async def _mk(auth_db: AsyncSession, name: str) -> AuthUser:
    return await auth_user_uid(auth_db, username=name, nickname=name)


def _hdr(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


async def _room(
    db: AsyncSession, room_id: str, owner: AuthUser, *, account_id: str
) -> None:
    """建房间并把 owner 设为房主。

    房间与成员现在存业务库（不再是 Tinode topic），邀请/禁言等治理操作都要求
    调用者已是房间成员，故测试需要显式建房间。
    """
    db.add(ChatRoom(id=room_id, type="group", owner_id=account_id, public={}))
    await db.flush()
    db.add(
        ChatMember(
            room_id=room_id,
            account_id=account_id,
            user_id=owner.id,
            role="owner",
        )
    )
    await db.flush()


async def _message(
    db: AsyncSession, room_id: str, *, seq: int, sender: str
) -> str:
    """建一条未撤回的消息行，返回其 id（``<room>:<seq>``）。

    置顶列表只返回**真实存在且未删除**的消息，所以 pin 之前必须先有消息行。
    """
    message_id = f"{room_id}:{seq}"
    db.add(
        ChatMessage(
            id=message_id,
            room_id=room_id,
            sender_id=sender,
            seq=seq,
            kind="message",
            payload={"txt": "hi"},
            client_msg_id=f"c{seq}",
        )
    )
    await db.flush()
    return message_id


async def _link(auth_db: AsyncSession, user: AuthUser, uid: str) -> None:
    auth_db.add(ChatAccountLink(user_id=user.id, chat_uid=uid))
    await auth_db.flush()


async def test_search_users_and_resolve_uids(
    client: AsyncClient,
    auth_db: AsyncSession,
    auth_seam_realm: None,
) -> None:
    alice = await _mk(auth_db, "alice")
    bob = await _mk(auth_db, "bob")
    await _link(auth_db, bob, "usrbobUid12345")

    resp = await client.get(
        "/api/v1/chat/users/search",
        params={"query": "bo"},
        headers=_hdr(alice),
    )
    assert resp.status_code == 200
    rows = resp.json()
    assert [row["id"] for row in rows] == [str(bob.id)]
    assert rows[0]["chat_uid"] == "usrbobUid12345"

    resp = await client.post(
        "/api/v1/chat/uids/resolve",
        json={"account_ids": [str(alice.id), str(bob.id)]},
        headers=_hdr(alice),
    )
    data = {row["account_id"]: row["chat_uid"] for row in resp.json()}
    # resolve_uids 为活跃账号按需开通聊天标识（不再依赖 Tinode 首次登录建号）。
    assert data[str(alice.id)] == f"usr{alice.id.hex}"
    assert data[str(bob.id)] == "usrbobUid12345"

    resp = await client.post(
        "/api/v1/chat/profiles/resolve",
        json={"chat_uids": ["usrbobUid12345"]},
        headers=_hdr(alice),
    )
    profiles = resp.json()
    assert profiles[0]["account_id"] == str(bob.id)
    assert profiles[0]["name"] == "bob"


async def test_invite_flow_notifies_and_accepts(
    client: AsyncClient,
    db: AsyncSession,
    auth_db: AsyncSession,
    auth_seam_realm: None,
) -> None:
    alice = await _mk(auth_db, "alice")
    bob = await _mk(auth_db, "bob")
    await _room(db, "grpTestRoom01", alice, account_id=f"usr{alice.id.hex}")

    resp = await client.post(
        "/api/v1/chat/invites",
        json={
            "room_id": "grpTestRoom01",
            "user_id": str(bob.id),
            "room_name": "测试群",
        },
        headers=_hdr(alice),
    )
    assert resp.status_code == 200
    invite = resp.json()
    assert invite["room_name"] == "测试群"

    resp = await client.get("/api/v1/chat/invites", headers=_hdr(bob))
    pending = resp.json()
    assert len(pending) == 1
    assert pending[0]["inviter_name"] == "alice"

    resp = await client.post(
        "/api/v1/chat/rooms/grpTestRoom01/invites/accept", headers=_hdr(bob)
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "accepted"

    resp = await client.get("/api/v1/chat/invites", headers=_hdr(bob))
    assert resp.json() == []

    row = await db.scalar(select(ChatInvite))
    assert row is not None and row.status == "accepted"

    # 重复接受：没有待处理邀请。
    resp = await client.post(
        "/api/v1/chat/rooms/grpTestRoom01/invites/accept", headers=_hdr(bob)
    )
    assert resp.json()["code"] != 0


async def test_cannot_invite_self_or_unknown_user(
    client: AsyncClient,
    auth_db: AsyncSession,
    auth_seam_realm: None,
) -> None:
    alice = await _mk(auth_db, "alice")
    resp = await client.post(
        "/api/v1/chat/invites",
        json={"room_id": "grpA", "user_id": str(alice.id)},
        headers=_hdr(alice),
    )
    assert resp.json()["code"] != 0

    resp = await client.post(
        "/api/v1/chat/invites",
        json={"room_id": "grpA", "user_id": str(uuid.uuid4())},
        headers=_hdr(alice),
    )
    assert resp.json()["code"] != 0


async def test_report_message_enters_admin_queue(
    client: AsyncClient,
    db: AsyncSession,
    auth_db: AsyncSession,
    auth_seam_realm: None,
) -> None:
    alice = await _mk(auth_db, "alice")
    resp = await client.post(
        "/api/v1/chat/reports",
        json={
            "room_id": "grpTestRoom01",
            "message_id": "grpTestRoom01:42",
            "reason": "垃圾广告",
            "detail": "重复刷屏",
        },
        headers=_hdr(alice),
    )
    assert resp.json() == {"ok": True}
    row = await db.scalar(select(Report).where(Report.type == "chat"))
    assert row is not None
    assert row.target_id == "grpTestRoom01:42"
    assert row.reporter_id == alice.id
    assert "重复刷屏" in row.reason


async def test_admin_ban_and_bridge_rejection(
    client: AsyncClient,
    auth_db: AsyncSession,
    auth_seam_realm: None,
    auth_app_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 封禁要经 Centrifugo API 踢掉该用户已有连接（否则封禁不能立即生效），
    # 这里只记录调用，不连真实服务。
    from app.config import settings
    from app.modules.chat import realtime

    calls: list[tuple[str, dict[str, Any]]] = []

    class _Response:
        status_code = 200

        def json(self) -> dict[str, Any]:
            return {"result": {}}

    class _Client:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> _Response:
            calls.append((url, kwargs.get("json", {})))
            return _Response()

    monkeypatch.setattr(settings, "centrifugo_api_key", "private-key")
    monkeypatch.setattr(settings, "centrifugo_url", "http://realtime:8000")
    monkeypatch.setattr(realtime.httpx, "AsyncClient", _Client)
    # 连接 JWT 由 AUTH 进程签发，需要独立的连接令牌密钥（至少 32 字符）。
    from auth.config import settings as auth_settings

    monkeypatch.setattr(auth_settings, "centrifugo_token_secret", "c" * 32)

    admin = await auth_user_uid(
        auth_db, username="root", account_level="admin", with_token=True
    )
    bob = await _mk(auth_db, "bob")

    resp = await client.put(
        f"/api/v1/admin/chat/bans/{bob.id}",
        json={"reason": "违规", "until": None},
        headers=_hdr(admin),
    )
    assert resp.status_code == 200
    assert (await auth_db.get(ChatBan, bob.id)) is not None
    # 封禁必须立即断开该账号的既有连接。
    assert calls and calls[0][0].endswith("/api/disconnect")
    assert calls[0][1]["user"] == str(bob.id)

    # 实时令牌：被封禁账号换不到 Centrifugo 连接 JWT。
    resp = await auth_app_client.post(
        "/api/v1/auth/centrifugo/connect-token",
        json={"device_id": "test-device"},
        headers=_hdr(bob),
    )
    assert resp.status_code == 403, resp.text

    # 解封后恢复。
    resp = await client.delete(
        f"/api/v1/admin/chat/bans/{bob.id}", headers=_hdr(admin)
    )
    assert resp.json() == {"removed": True}
    resp = await auth_app_client.post(
        "/api/v1/auth/centrifugo/connect-token",
        json={"device_id": "test-device"},
        headers=_hdr(bob),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["user_id"] == str(bob.id)


async def test_message_pins_round_trip(
    client: AsyncClient,
    db: AsyncSession,
    auth_db: AsyncSession,
    auth_seam_realm: None,
) -> None:
    alice = await _mk(auth_db, "alice")
    room = "grp_pin_demo"
    sender = f"usr{alice.id.hex}"
    await _room(db, room, alice, account_id=sender)
    await _message(db, room, seq=12, sender=sender)
    await _message(db, room, seq=13, sender=sender)
    base = f"/api/v1/chat/rooms/{room}/pins"

    empty = await client.get(base, headers=_hdr(alice))
    assert empty.status_code == 200, empty.text
    assert empty.json() == []

    created = await client.post(
        base,
        headers=_hdr(alice),
        json={
            "message_id": f"{room}:12",
            # 2100-01-01 epoch millis
            "expires_at": 4102444800000,
            "message": {"id": f"{room}:12", "type": "text"},
        },
    )
    assert created.status_code == 200, created.text
    pin = created.json()
    assert pin["message_id"] == f"{room}:12"
    assert pin["pinned_by_member_id"] == str(alice.id)
    assert pin["message"] == {"id": f"{room}:12", "type": "text"}

    # 同一消息重复 pin 幂等：保留 id/置顶者，只刷新到期与快照。
    again = await client.post(
        base,
        headers=_hdr(alice),
        json={"message_id": f"{room}:12", "expires_at": None},
    )
    assert again.json()["id"] == pin["id"]
    assert again.json()["expires_at"] is None

    listed = await client.get(base, headers=_hdr(alice))
    assert [row["id"] for row in listed.json()] == [pin["id"]]

    # 已过期的置顶默认不返回，include_expired 才给。
    await client.post(
        base,
        headers=_hdr(alice),
        json={"message_id": f"{room}:13", "expires_at": 1},
    )
    default = await client.get(base, headers=_hdr(alice))
    assert all(row["message_id"] != f"{room}:13" for row in default.json())
    with_expired = await client.get(
        base, headers=_hdr(alice), params={"include_expired": "true"}
    )
    assert any(row["message_id"] == f"{room}:13" for row in with_expired.json())

    removed = await client.delete(
        f"{base}/{pin['id']}", headers=_hdr(alice)
    )
    assert removed.status_code == 200, removed.text
    assert removed.json()["message_id"] == f"{room}:12"
    remaining = await client.get(base, headers=_hdr(alice))
    assert remaining.json() == []

    missing = await client.delete(f"{base}/{uuid.uuid4()}", headers=_hdr(alice))
    assert missing.status_code == 404
