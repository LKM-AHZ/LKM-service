"""聊天业务面扩展：房间分组、成员状态/禁言、房间 MLS、按账号解析资料。"""

from __future__ import annotations

import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.models import ChatMember, ChatRoom
from app.modules.e2ee.models import E2eeGroupDevice
from app.modules.notification.models import Notification
from tests.conftest import AuthUser, Client, auth_user_uid


async def _user(
    auth_db: AsyncSession, name: str, *, role: str = "member"
) -> AuthUser:
    return await auth_user_uid(
        auth_db, username=name, nickname=name.title(), role=role
    )


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


async def _room(
    db: AsyncSession, room_id: str, *members: AuthUser, owner: AuthUser | None = None
) -> None:
    """建房间并把给定用户设为成员。

    带 ``room_id`` 的路由统一经 ``require_chat_access`` 校验房间成员身份，
    故治理类用例必须先建房间与成员行。``owner`` 缺省取第一个成员；禁言他人等
    管理动作要求 ``owner``/``admin`` 角色。
    """
    owner = owner or members[0]
    db.add(ChatRoom(id=room_id, type="group", owner_id=f"usr{owner.id.hex}", public={}))
    await db.flush()
    for member in members:
        db.add(
            ChatMember(
                room_id=room_id,
                account_id=f"usr{member.id.hex}",
                user_id=member.id,
                role="owner" if member is owner else "member",
            )
        )
    await db.flush()


async def test_resolve_profiles_by_account_ids(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    resolved = await client.post(
        "/api/v1/chat/profiles/resolve",
        headers=_h(alice),
        json={"account_ids": [str(alice.id)]},
    )
    assert resolved.status_code == 200, resolved.text
    row = resolved.json()[0]
    assert row["account_id"] == str(alice.id)
    assert row["username"] == "alice"


async def test_group_crud_and_room_assignment(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await _room(db, "roomA", alice)
    created = await client.post(
        "/api/v1/chat/groups",
        headers=_h(alice),
        json={"name": "Work", "color": "#fff", "icon": "work", "order": 2},
    )
    assert created.status_code == 200, created.text
    group_id = created.json()["id"]
    assert created.json()["order"] == 2

    patched = await client.patch(
        f"/api/v1/chat/groups/{group_id}",
        headers=_h(alice),
        json={"name": "Day job"},
    )
    assert patched.json()["name"] == "Day job"

    assigned = await client.patch(
        "/api/v1/chat/rooms/roomA/group",
        headers=_h(alice),
        json={"group_id": group_id},
    )
    assert assigned.status_code == 200

    listed = await client.get("/api/v1/chat/groups", headers=_h(alice))
    assert listed.json()[0]["room_ids"] == ["roomA"]

    unassigned = await client.patch(
        "/api/v1/chat/rooms/roomA/group",
        headers=_h(alice),
        json={"group_id": None},
    )
    assert unassigned.status_code == 200
    assert (
        await client.get("/api/v1/chat/groups", headers=_h(alice))
    ).json()[0]["room_ids"] == []

    removed = await client.delete(
        f"/api/v1/chat/groups/{group_id}", headers=_h(alice)
    )
    assert removed.status_code == 200
    assert (
        await client.get("/api/v1/chat/groups", headers=_h(alice))
    ).json() == []


async def test_member_state_and_timeout(
    client: Client, db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    admin = await _user(auth_db, "root", role="admin")
    await _room(db, "roomA", alice, admin, owner=admin)
    until = (datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1))
    until_iso = until.isoformat()
    alice_uid = f"usr{alice.id.hex}"
    admin_uid = f"usr{admin.id.hex}"

    # 改自己的成员状态不需要管理权限。
    patched = await client.patch(
        f"/api/v1/chat/rooms/roomA/members/{alice_uid}/state",
        headers=_h(alice),
        json={"notify_level": 1, "nick": "Al"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["notify"] == 1
    assert patched.json()["nick"] == "Al"

    states = await client.get(
        "/api/v1/chat/rooms/roomA/members/state", headers=_h(alice)
    )
    assert states.json()[0]["account_id"] == alice_uid
    assert states.json()[0]["notify"] == 1

    # 禁言他人属于管理动作：普通成员被拒，房主放行。
    forbidden = await client.post(
        f"/api/v1/chat/rooms/roomA/members/{admin_uid}/timeout",
        headers=_h(alice),
        json={"timeout_until": until_iso},
    )
    assert forbidden.status_code == 403

    muted = await client.post(
        f"/api/v1/chat/rooms/roomA/members/{alice_uid}/timeout",
        headers=_h(admin),
        json={"timeout_until": until_iso},
    )
    assert muted.status_code == 200, muted.text
    assert muted.json()["timeout_until"] is not None

    cleared = await client.delete(
        f"/api/v1/chat/rooms/roomA/members/{alice_uid}/timeout", headers=_h(admin)
    )
    assert cleared.json()["timeout_until"] is None

    nick_cleared = await client.delete(
        f"/api/v1/chat/rooms/roomA/members/{alice_uid}/nick", headers=_h(alice)
    )
    assert nick_cleared.json()["nick"] is None


async def test_room_mls_enable_and_device_registration(
    client: Client,
    db: AsyncSession,
    auth_db: AsyncSession,
    auth_seam_realm: None,
) -> None:
    alice = await _user(auth_db, "alice")
    await _room(db, "roomA", alice)
    default = await client.get(
        "/api/v1/chat/rooms/roomA/mls", headers=_h(alice)
    )
    assert default.json()["encryption_mode"] == 0

    enabled = await client.post(
        "/api/v1/chat/rooms/roomA/mls/enable", headers=_h(alice)
    )
    assert enabled.json()["encryption_mode"] == 3
    assert (
        await client.get("/api/v1/chat/rooms/roomA/mls", headers=_h(alice))
    ).json()["encryption_mode"] == 3

    joined = await client.post(
        "/api/v1/chat/rooms/roomA/devices/me/joined",
        headers=_h(alice),
        json={"mls_device_id": "a1", "epoch": 1},
    )
    assert joined.status_code == 200, joined.text

    row = await db.scalar(
        select(E2eeGroupDevice).where(
            E2eeGroupDevice.group_id == "room:roomA",
            E2eeGroupDevice.device_id == "a1",
        )
    )
    assert row is not None
    assert row.account_id == alice.id


async def test_realtime_call_lifecycle(
    client: Client,
    auth_db: AsyncSession,
    db: AsyncSession,
    auth_seam_realm: None,
    monkeypatch,
) -> None:
    from pydantic import SecretStr

    from app.config import settings

    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    await _room(db, "roomA", alice, bob)

    unconfigured = await client.get(
        "/api/v1/chat/realtime/roomA/join", headers=_h(alice)
    )
    assert unconfigured.status_code == 503

    monkeypatch.setattr(settings, "livekit_url", "http://127.0.0.1:9")
    monkeypatch.setattr(settings, "livekit_api_key", "devkey")
    monkeypatch.setattr(
        settings, "livekit_api_secret", SecretStr("s" * 40)
    )

    joined = await client.get(
        "/api/v1/chat/realtime/roomA/join", headers=_h(alice)
    )
    assert joined.status_code == 200, joined.text
    body = joined.json()
    assert body["provider"] == "livekit"
    assert body["call_id"]
    assert body["token"].count(".") == 2

    current = await client.get(
        "/api/v1/chat/realtime/roomA", headers=_h(alice)
    )
    assert current.status_code == 200
    assert current.json()["id"] == body["call_id"]

    invited = await client.post(
        f"/api/v1/chat/realtime/roomA/invite/{bob.id}", headers=_h(alice)
    )
    assert invited.status_code == 200, invited.text
    note = await db.scalar(
        select(Notification)
        .where(
            Notification.user_id == bob.id,
            Notification.type == "call_invited",
        )
        .order_by(Notification.created_at.desc())
    )
    assert note is not None
    assert note.payload["room_id"] == "roomA"
    assert note.payload["call_id"] == body["call_id"]
    assert note.payload["caller_id"] == str(alice.id)

    ended = await client.delete(
        "/api/v1/chat/realtime/roomA", headers=_h(alice)
    )
    assert ended.status_code == 200
    assert (
        await client.get("/api/v1/chat/realtime/roomA", headers=_h(alice))
    ).status_code == 404
