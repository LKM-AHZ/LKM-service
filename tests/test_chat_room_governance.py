"""群公告、全员禁言、群号搜索。

三项都是房间级治理：公告与全员禁言只能由群主/管理员操作，全员禁言对普通成员
生效但对管理层放行（否则群主自己也被锁在门外）。搜索只回公开房间——私密房间
即使知道群号也不能被搜出来，否则群号就成了枚举私密房间的入口。
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatMember, ChatRoom
from tests.conftest import AuthUser, Client, auth_user_uid


@pytest.fixture(autouse=True)
def _chat_outbox_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    """公告/禁言/发消息都要入实时队列；未配消息总线时 ``enqueue_realtime`` 直接 503。"""
    from app.config import settings

    monkeypatch.setattr(
        type(settings), "message_bus_enabled", property(lambda self: True)
    )


async def _user(auth_db: AsyncSession, name: str) -> AuthUser:
    return await auth_user_uid(auth_db, username=name, nickname=name.title())


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


def _uid(user: AuthUser) -> str:
    return f"usr{user.id.hex}"


async def _room(
    db: AsyncSession,
    room_id: str,
    *,
    owner: AuthUser,
    members: tuple[tuple[AuthUser, str], ...] = (),
    name: str = "",
    is_public: bool = True,
    room_type: str = "group",
    room_number: int | None = None,
) -> ChatRoom:
    room = ChatRoom(
        id=room_id,
        type=room_type,
        owner_id=_uid(owner),
        public={"fn": name} if name else {},
        is_public=is_public,
        room_number=room_number,
    )
    db.add(room)
    await db.flush()
    db.add(
        ChatMember(
            room_id=room_id,
            account_id=_uid(owner),
            user_id=owner.id,
            role="owner",
        )
    )
    for member, role in members:
        db.add(
            ChatMember(
                room_id=room_id,
                account_id=_uid(member),
                user_id=member.id,
                role=role,
            )
        )
    await db.flush()
    return room


async def _send(client: Client, user: AuthUser, room_id: str, key: str):
    return await client.post(
        f"/api/v1/chat/rooms/{room_id}/messages",
        headers=_h(user),
        json={"client_msg_id": key, "kind": "message", "payload": {"txt": "hi"}},
    )


# ── 群公告 ────────────────────────────────────────────────────────────────


async def test_owner_and_admin_can_edit_announcement(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    admin = await _user(auth_db, "admin")
    await _room(db, "roomA", owner=owner, members=((admin, "admin"),))

    by_owner = await client.put(
        "/api/v1/chat/rooms/roomA/announcement",
        headers=_h(owner),
        json={"announcement": "  周五晚上八点开会  "},
    )
    assert by_owner.status_code == 200, by_owner.text
    assert by_owner.json()["announcement"] == "周五晚上八点开会"
    assert by_owner.json()["announcement_author"] == _uid(owner)

    by_admin = await client.put(
        "/api/v1/chat/rooms/roomA/announcement",
        headers=_h(admin),
        json={"announcement": "改到周六"},
    )
    assert by_admin.status_code == 200, by_admin.text
    assert by_admin.json()["announcement_author"] == _uid(admin)


async def test_plain_member_cannot_edit_announcement(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    bob = await _user(auth_db, "bob")
    await _room(db, "roomA", owner=owner, members=((bob, "member"),))

    denied = await client.put(
        "/api/v1/chat/rooms/roomA/announcement",
        headers=_h(bob),
        json={"announcement": "我要当群主"},
    )
    assert denied.status_code == 403, denied.text


async def test_clearing_announcement_drops_author(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    """撤下公告后不该残留「谁改的 / 什么时候改的」，否则读端会指向不存在的公告。"""
    owner = await _user(auth_db, "owner")
    await _room(db, "roomA", owner=owner)

    await client.put(
        "/api/v1/chat/rooms/roomA/announcement",
        headers=_h(owner),
        json={"announcement": "临时通知"},
    )
    cleared = await client.put(
        "/api/v1/chat/rooms/roomA/announcement",
        headers=_h(owner),
        json={"announcement": "   "},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["announcement"] is None
    assert cleared.json()["announcement_author"] is None
    assert cleared.json()["announcement_updated_at"] is None


async def test_announcement_length_is_capped(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    await _room(db, "roomA", owner=owner)

    too_long = await client.put(
        "/api/v1/chat/rooms/roomA/announcement",
        headers=_h(owner),
        json={"announcement": "字" * 2001},
    )
    assert too_long.status_code in (400, 422), too_long.text


# ── 全员禁言 ──────────────────────────────────────────────────────────────


async def test_mute_all_blocks_members_but_not_managers(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    admin = await _user(auth_db, "admin")
    bob = await _user(auth_db, "bob")
    await _room(db, "roomA", owner=owner, members=((admin, "admin"), (bob, "member")))

    before = await _send(client, bob, "roomA", "before")
    assert before.status_code == 200, before.text

    muted = await client.put(
        "/api/v1/chat/rooms/roomA/mute-all",
        headers=_h(owner),
        json={"enabled": True},
    )
    assert muted.status_code == 200, muted.text
    assert muted.json()["mute_all"] is True

    blocked = await _send(client, bob, "roomA", "blocked")
    assert blocked.status_code == 403, blocked.text
    assert "muted" in blocked.text.lower()

    # 管理层必须还能说话，否则群主把自己也锁在门外。
    assert (await _send(client, admin, "roomA", "admin-talk")).status_code == 200
    assert (await _send(client, owner, "roomA", "owner-talk")).status_code == 200

    reopened = await client.put(
        "/api/v1/chat/rooms/roomA/mute-all",
        headers=_h(admin),
        json={"enabled": False},
    )
    assert reopened.status_code == 200, reopened.text
    assert (await _send(client, bob, "roomA", "after")).status_code == 200


async def test_plain_member_cannot_toggle_mute_all(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    bob = await _user(auth_db, "bob")
    await _room(db, "roomA", owner=owner, members=((bob, "member"),))

    denied = await client.put(
        "/api/v1/chat/rooms/roomA/mute-all",
        headers=_h(bob),
        json={"enabled": True},
    )
    assert denied.status_code == 403, denied.text


# ── 群号搜索 ──────────────────────────────────────────────────────────────


async def test_search_by_room_number_is_exact(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    await _room(db, "roomA", owner=owner, name="读书会", room_number=10000001)
    await _room(db, "roomB", owner=owner, name="读书会二组", room_number=10000002)

    found = await client.get(
        "/api/v1/chat/rooms/search",
        headers=_h(owner),
        params={"query": "10000002"},
    )
    assert found.status_code == 200, found.text
    assert found.headers["X-Total"] == "1"
    assert [row["topic"] for row in found.json()] == ["roomB"]
    assert found.json()[0]["room_number"] == 10000002
    assert found.json()[0]["member_count"] == 1
    assert found.json()[0]["is_member"] is True


async def test_search_by_name_is_fuzzy_and_escapes_wildcards(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    await _room(db, "roomA", owner=owner, name="读书会", room_number=10000001)
    await _room(db, "roomB", owner=owner, name="游戏群", room_number=10000002)

    hit = await client.get(
        "/api/v1/chat/rooms/search", headers=_h(owner), params={"query": "读书"}
    )
    assert [row["topic"] for row in hit.json()] == ["roomA"]

    # ``%`` 是用户输入的字面量，不能当通配符把全部房间捞出来。
    escaped = await client.get(
        "/api/v1/chat/rooms/search", headers=_h(owner), params={"query": "%"}
    )
    assert escaped.status_code == 200, escaped.text
    assert escaped.json() == []
    assert escaped.headers["X-Total"] == "0"


async def test_search_never_leaks_private_or_direct_rooms(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    bob = await _user(auth_db, "bob")
    await _room(db, "roomA", owner=owner, name="公开群", room_number=10000001)
    await _room(
        db,
        "roomB",
        owner=owner,
        name="私密群",
        is_public=False,
        room_number=10000002,
    )
    await _room(
        db,
        "roomC",
        owner=owner,
        name="私聊",
        room_type="direct",
        room_number=10000003,
    )

    by_name = await client.get(
        "/api/v1/chat/rooms/search", headers=_h(bob), params={"query": "群"}
    )
    assert [row["topic"] for row in by_name.json()] == ["roomA"]

    # 知道群号也不等于能查到私密房间。
    by_number = await client.get(
        "/api/v1/chat/rooms/search", headers=_h(bob), params={"query": "10000002"}
    )
    assert by_number.json() == []
    assert by_number.headers["X-Total"] == "0"

    direct = await client.get(
        "/api/v1/chat/rooms/search", headers=_h(bob), params={"query": "10000003"}
    )
    assert direct.json() == []


async def test_search_marks_rooms_the_caller_has_not_joined(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    bob = await _user(auth_db, "bob")
    await _room(db, "roomA", owner=owner, name="公开群", room_number=10000001)

    found = await client.get(
        "/api/v1/chat/rooms/search", headers=_h(bob), params={"query": "10000001"}
    )
    assert found.status_code == 200, found.text
    assert found.json()[0]["is_member"] is False
    assert found.json()[0]["member_count"] == 1

    joined = await client.post("/api/v1/chat/rooms/roomA/join", headers=_h(bob))
    assert joined.status_code == 200, joined.text

    after = await client.get(
        "/api/v1/chat/rooms/search", headers=_h(bob), params={"query": "10000001"}
    )
    assert after.json()[0]["is_member"] is True
    assert after.json()[0]["member_count"] == 2
