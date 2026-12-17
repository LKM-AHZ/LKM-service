"""群成员上限与成员列表分页。

上限校验必须落在房间行锁内（并发入群不能超卖），成员列表必须服务端分页并返回
``X-Total``——否则大群的列表响应体与客户端翻页判断都会退化。
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatMember, ChatRoom
from tests.conftest import AuthUser, Client, auth_user_uid


@pytest.fixture(autouse=True)
def _chat_outbox_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    """入群要广播实时事件；未配消息总线时 ``enqueue_realtime`` 直接 503。"""
    from app.config import settings

    monkeypatch.setattr(
        type(settings), "message_bus_enabled", property(lambda self: True)
    )


@pytest.fixture(autouse=True)
def _no_presence(monkeypatch: pytest.MonkeyPatch) -> None:
    """成员列表要查 Centrifugo 在线状态；测试环境不连实时服务。"""
    from app.modules.chat import router_messages

    async def online_users(uids: list[str]) -> set[str]:
        return set()

    monkeypatch.setattr(router_messages.presence, "online_users", online_users)


async def _user(auth_db: AsyncSession, name: str) -> AuthUser:
    return await auth_user_uid(auth_db, username=name, nickname=name.title())


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


def _uid(user: AuthUser) -> str:
    return f"usr{user.id.hex}"


async def _room(
    db: AsyncSession,
    room_id: str,
    *members: AuthUser,
    owner: AuthUser,
    max_members: int,
) -> None:
    db.add(
        ChatRoom(
            id=room_id,
            type="group",
            owner_id=_uid(owner),
            public={},
            is_public=True,
            max_members=max_members,
        )
    )
    await db.flush()
    for member in members:
        db.add(
            ChatMember(
                room_id=room_id,
                account_id=_uid(member),
                user_id=member.id,
                role="owner" if member is owner else "member",
            )
        )
    await db.flush()


async def test_room_json_reports_limit(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    await _room(db, "roomA", owner, owner=owner, max_members=3000)

    room = await client.get("/api/v1/chat/rooms/roomA", headers=_h(owner))
    assert room.status_code == 200, room.text
    assert room.json()["max_members"] == 3000


async def test_join_is_rejected_when_room_is_full(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    bob = await _user(auth_db, "bob")
    await _room(db, "roomA", owner, owner=owner, max_members=1)

    denied = await client.post("/api/v1/chat/rooms/roomA/join", headers=_h(bob))
    assert denied.status_code == 409, denied.text
    assert "full" in denied.text.lower()


async def test_owner_cannot_add_member_when_room_is_full(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    bob = await _user(auth_db, "bob")
    await _room(db, "roomA", owner, owner=owner, max_members=1)

    denied = await client.put(
        f"/api/v1/chat/rooms/roomA/members/{_uid(bob)}", headers=_h(owner)
    )
    assert denied.status_code == 409, denied.text


async def test_join_fits_within_limit(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    bob = await _user(auth_db, "bob")
    await _room(db, "roomA", owner, owner=owner, max_members=2)

    joined = await client.post("/api/v1/chat/rooms/roomA/join", headers=_h(bob))
    assert joined.status_code == 200, joined.text


async def test_rejoining_does_not_consume_a_new_slot(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    """已退群的人重新加入不占新名额，否则满员房间里谁也回不来。"""
    owner = await _user(auth_db, "owner")
    bob = await _user(auth_db, "bob")
    await _room(db, "roomA", owner, bob, owner=owner, max_members=2)

    left = await client.delete(
        f"/api/v1/chat/rooms/roomA/members/{_uid(bob)}", headers=_h(bob)
    )
    assert left.status_code == 200, left.text

    rejoined = await client.post("/api/v1/chat/rooms/roomA/join", headers=_h(bob))
    assert rejoined.status_code == 200, rejoined.text


async def test_member_list_paginates_with_total_header(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    members = [await _user(auth_db, f"m{i}") for i in range(4)]
    await _room(db, "roomA", owner, *members, owner=owner, max_members=3000)

    first = await client.get(
        "/api/v1/chat/rooms/roomA/members",
        headers=_h(owner),
        params={"offset": 0, "take": 2},
    )
    assert first.status_code == 200, first.text
    assert first.headers["X-Total"] == "5"
    assert len(first.json()) == 2

    second = await client.get(
        "/api/v1/chat/rooms/roomA/members",
        headers=_h(owner),
        params={"offset": 2, "take": 2},
    )
    assert second.status_code == 200, second.text
    assert second.headers["X-Total"] == "5"
    assert len(second.json()) == 2

    # 两页不重不漏。
    seen = {row["user"] for row in first.json()} | {
        row["user"] for row in second.json()
    }
    assert len(seen) == 4

    past_end = await client.get(
        "/api/v1/chat/rooms/roomA/members",
        headers=_h(owner),
        params={"offset": 5, "take": 2},
    )
    assert past_end.status_code == 200, past_end.text
    assert past_end.json() == []
