"""房间三级权限：群主 / 管理员 / 群员。

覆盖层级规则本身——管理员之间互不可管、群主不可被任何人管理、只有群主能任免
管理员与转让群主。
"""

from __future__ import annotations

import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatMember, ChatRoom
from tests.conftest import AuthUser, Client, auth_user_uid


@pytest.fixture(autouse=True)
def _chat_outbox_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    """角色变更要广播实时事件；未配消息总线时 ``enqueue_realtime`` 直接 503。

    与 ``tests/test_chat.py`` 一致：显式打开总线开关（只入 outbox 表，不连 broker）。
    """
    from app.config import settings

    monkeypatch.setattr(
        type(settings), "message_bus_enabled", property(lambda self: True)
    )


async def _user(
    auth_db: AsyncSession, name: str, *, role: str = "member"
) -> AuthUser:
    return await auth_user_uid(
        auth_db, username=name, nickname=name.title(), role=role
    )


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


def _uid(user: AuthUser) -> str:
    return f"usr{user.id.hex}"


async def _room(
    db: AsyncSession,
    room_id: str,
    *members: tuple[AuthUser, str],
    owner: AuthUser,
) -> None:
    """建房间并按给定角色落成员行。"""
    db.add(
        ChatRoom(
            id=room_id, type="group", owner_id=_uid(owner), public={}
        )
    )
    await db.flush()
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


async def _role_of(db: AsyncSession, room_id: str, user: AuthUser) -> str | None:
    row = await db.scalar(
        select(ChatMember).where(
            ChatMember.room_id == room_id, ChatMember.account_id == _uid(user)
        )
    )
    return None if row is None else row.role


async def test_owner_promotes_and_demotes_admin(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    bob = await _user(auth_db, "bob")
    await _room(
        db, "roomA", (owner, "owner"), (bob, "member"), owner=owner
    )

    promoted = await client.patch(
        f"/api/v1/chat/rooms/roomA/members/{_uid(bob)}/role",
        headers=_h(owner),
        json={"role": "admin"},
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["role"] == "admin"
    assert await _role_of(db, "roomA", bob) == "admin"

    demoted = await client.patch(
        f"/api/v1/chat/rooms/roomA/members/{_uid(bob)}/role",
        headers=_h(owner),
        json={"role": "member"},
    )
    assert demoted.status_code == 200, demoted.text
    assert await _role_of(db, "roomA", bob) == "member"


async def test_only_owner_changes_roles(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    admin = await _user(auth_db, "admin")
    bob = await _user(auth_db, "bob")
    await _room(
        db,
        "roomA",
        (owner, "owner"),
        (admin, "admin"),
        (bob, "member"),
        owner=owner,
    )

    # 管理员不能任命管理员。
    by_admin = await client.patch(
        f"/api/v1/chat/rooms/roomA/members/{_uid(bob)}/role",
        headers=_h(admin),
        json={"role": "admin"},
    )
    assert by_admin.status_code == 403

    # 普通成员更不能。
    by_member = await client.patch(
        f"/api/v1/chat/rooms/roomA/members/{_uid(admin)}/role",
        headers=_h(bob),
        json={"role": "member"},
    )
    assert by_member.status_code == 403

    # 群主不能直接改自己的角色（转让才是唯一路径）。
    self_change = await client.patch(
        f"/api/v1/chat/rooms/roomA/members/{_uid(owner)}/role",
        headers=_h(owner),
        json={"role": "admin"},
    )
    assert self_change.status_code == 409

    # 角色取值只有 admin/member；owner 不在可直接任命的集合里。
    invalid = await client.patch(
        f"/api/v1/chat/rooms/roomA/members/{_uid(bob)}/role",
        headers=_h(owner),
        json={"role": "owner"},
    )
    assert invalid.status_code == 422
    assert await _role_of(db, "roomA", bob) == "member"


async def test_admin_cannot_manage_owner_or_other_admins(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    admin = await _user(auth_db, "admin")
    other_admin = await _user(auth_db, "other")
    bob = await _user(auth_db, "bob")
    await _room(
        db,
        "roomA",
        (owner, "owner"),
        (admin, "admin"),
        (other_admin, "admin"),
        (bob, "member"),
        owner=owner,
    )
    until = (
        datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
    ).isoformat()

    # 管理员可以禁言普通成员。
    ok = await client.post(
        f"/api/v1/chat/rooms/roomA/members/{_uid(bob)}/timeout",
        headers=_h(admin),
        json={"timeout_until": until},
    )
    assert ok.status_code == 200, ok.text

    # 管理员不能禁言群主，也不能禁言其他管理员。
    for target in (owner, other_admin):
        denied = await client.post(
            f"/api/v1/chat/rooms/roomA/members/{_uid(target)}/timeout",
            headers=_h(admin),
            json={"timeout_until": until},
        )
        assert denied.status_code == 403, denied.text

    # 管理员不能踢其他管理员或群主。
    for target in (owner, other_admin):
        denied = await client.delete(
            f"/api/v1/chat/rooms/roomA/members/{_uid(target)}",
            headers=_h(admin),
        )
        assert denied.status_code == 403, denied.text

    # 管理员可以踢普通成员。
    removed = await client.delete(
        f"/api/v1/chat/rooms/roomA/members/{_uid(bob)}", headers=_h(admin)
    )
    assert removed.status_code == 200, removed.text


async def test_owner_can_manage_admins(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    admin = await _user(auth_db, "admin")
    await _room(
        db, "roomA", (owner, "owner"), (admin, "admin"), owner=owner
    )
    until = (
        datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
    ).isoformat()

    muted = await client.post(
        f"/api/v1/chat/rooms/roomA/members/{_uid(admin)}/timeout",
        headers=_h(owner),
        json={"timeout_until": until},
    )
    assert muted.status_code == 200, muted.text

    removed = await client.delete(
        f"/api/v1/chat/rooms/roomA/members/{_uid(admin)}", headers=_h(owner)
    )
    assert removed.status_code == 200, removed.text


async def test_transfer_ownership(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    owner = await _user(auth_db, "owner")
    admin = await _user(auth_db, "admin")
    bob = await _user(auth_db, "bob")
    await _room(
        db,
        "roomA",
        (owner, "owner"),
        (admin, "admin"),
        (bob, "member"),
        owner=owner,
    )

    # 非群主不能转让。
    denied = await client.post(
        f"/api/v1/chat/rooms/roomA/members/{_uid(bob)}/transfer",
        headers=_h(admin),
    )
    assert denied.status_code == 403

    # 转让给非成员应 404。
    outsider = await _user(auth_db, "outsider")
    missing = await client.post(
        f"/api/v1/chat/rooms/roomA/members/{_uid(outsider)}/transfer",
        headers=_h(owner),
    )
    assert missing.status_code == 404

    transferred = await client.post(
        f"/api/v1/chat/rooms/roomA/members/{_uid(admin)}/transfer",
        headers=_h(owner),
    )
    assert transferred.status_code == 200, transferred.text
    assert transferred.json()["owner"] == _uid(admin)

    # 新群主接管，原群主降为管理员而不是被踢。
    assert await _role_of(db, "roomA", admin) == "owner"
    assert await _role_of(db, "roomA", owner) == "admin"

    # 原群主现在只是管理员，不能再转让。
    after = await client.post(
        f"/api/v1/chat/rooms/roomA/members/{_uid(bob)}/transfer",
        headers=_h(owner),
    )
    assert after.status_code == 403
