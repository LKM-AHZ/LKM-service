"""跨房间消息搜索索引：上报幂等、按账号隔离、按房间分组。"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatMember, ChatMessage, ChatRoom
from tests.conftest import AuthUser, Client, auth_user_uid


async def _user(auth_db: AsyncSession, name: str) -> AuthUser:
    return await auth_user_uid(auth_db, username=name, nickname=name.title())


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


async def _room_with_messages(
    db: AsyncSession, room: str, user: AuthUser, *message_ids: str
) -> None:
    """建房间、成员与消息行。

    索引上报要求调用者是房间成员，且只收录**真实存在且未撤回**的消息。
    """
    uid = f"usr{user.id.hex}"
    db.add(ChatRoom(id=room, type="group", owner_id=uid, public={}))
    await db.flush()
    db.add(ChatMember(room_id=room, account_id=uid, user_id=user.id, role="owner"))
    for seq, message_id in enumerate(message_ids, start=1):
        db.add(
            ChatMessage(
                id=message_id,
                room_id=room,
                sender_id=uid,
                seq=seq,
                kind="message",
                payload={"txt": "hi"},
                client_msg_id=f"{room}-c{seq}",
            )
        )
    await db.flush()


def _msg(room: str, mid: str, content: str, sent_at: str) -> dict:
    return {
        "room_id": room,
        "message_id": mid,
        "sender_uid": "usrA",
        "content": content,
        "sent_at": sent_at,
        "message": {
            "id": mid,
            "content": content,
            "chat_room_id": room,
            "type": "text",
        },
    }


async def test_index_and_search_messages(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await _room_with_messages(db, "room1", alice, "m1", "m3")
    await _room_with_messages(db, "room2", alice, "m2")
    payload = {
        "messages": [
            _msg("room1", "m1", "hello world", "2026-01-01T00:00:00Z"),
            _msg("room2", "m2", "hello again", "2026-01-02T00:00:00Z"),
            _msg("room1", "m3", "unrelated", "2026-01-03T00:00:00Z"),
        ]
    }
    indexed = await client.post(
        "/api/v1/chat/messages/index", headers=_h(alice), json=payload
    )
    assert indexed.status_code == 200, indexed.text
    assert indexed.json()["indexed"] == 3

    found = await client.get(
        "/api/v1/chat/messages/search",
        headers=_h(alice),
        params={"query": "hello", "take": 20},
    )
    assert found.status_code == 200, found.text
    assert found.headers["x-total"] == "2"
    groups = found.json()
    assert {group["messages"][0]["id"] for group in groups} == {"m1", "m2"}
    # 同房间消息聚合在一个分组里
    assert all(len(group["messages"]) == 1 for group in groups)

    # 幂等：重复上报不产生重复行
    await client.post(
        "/api/v1/chat/messages/index", headers=_h(alice), json=payload
    )
    again = await client.get(
        "/api/v1/chat/messages/search",
        headers=_h(alice),
        params={"query": "hello"},
    )
    assert again.headers["x-total"] == "2"

    # 房间过滤
    only_room2 = await client.get(
        "/api/v1/chat/messages/search",
        headers=_h(alice),
        params={"query": "hello", "room_ids": ["room2"]},
    )
    assert only_room2.headers["x-total"] == "1"
    assert only_room2.json()[0]["messages"][0]["id"] == "m2"


async def test_search_is_account_scoped(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    await _room_with_messages(db, "room1", alice, "m1")
    await client.post(
        "/api/v1/chat/messages/index",
        headers=_h(alice),
        json={"messages": [_msg("room1", "m1", "secret", "2026-01-01T00:00:00Z")]},
    )
    bob_search = await client.get(
        "/api/v1/chat/messages/search",
        headers=_h(bob),
        params={"query": "secret"},
    )
    assert bob_search.status_code == 200
    assert bob_search.headers["x-total"] == "0"
    assert bob_search.json() == []
