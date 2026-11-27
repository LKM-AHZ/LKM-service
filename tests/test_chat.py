"""聊天业务面：用户搜索、uid 映射、邀请审批、举报、封禁。

聊天消息本身在 Tinode，这里只测 LKM 侧的审批/治理面。auth 库行（TinodeLink）造在
``auth_db``；业务 HTTP 用 ``auth_seam_realm`` 让鉴权读同一 auth schema。
"""

from __future__ import annotations

import base64
import datetime
import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.admin.models import Report
from app.modules.chat.models import ChatInvite
from auth.models import ChatBan, TinodeLink
from tests.conftest import AuthUser, auth_user_uid

UTC = datetime.UTC


async def _mk(auth_db: AsyncSession, name: str) -> AuthUser:
    return await auth_user_uid(auth_db, username=name, nickname=name)


def _hdr(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


async def _link(auth_db: AsyncSession, user: AuthUser, uid: str) -> None:
    auth_db.add(TinodeLink(user_id=user.id, tinode_uid=uid))
    await auth_db.flush()


async def test_search_users_and_resolve_uids(
    client: AsyncClient,
    auth_db: AsyncSession,
    auth_seam_realm: None,
) -> None:
    alice = await _mk(auth_db, "alice")
    bob = await _mk(auth_db, "bob")
    await _link(auth_db, bob, "bobUid12345")

    resp = await client.get(
        "/api/v1/chat/users/search",
        params={"query": "bo"},
        headers=_hdr(alice),
    )
    assert resp.status_code == 200
    rows = resp.json()
    assert [row["id"] for row in rows] == [str(bob.id)]
    assert rows[0]["tinode_uid"] == "usrbobUid12345"

    resp = await client.post(
        "/api/v1/chat/uids/resolve",
        json={"account_ids": [str(alice.id), str(bob.id)]},
        headers=_hdr(alice),
    )
    data = {row["account_id"]: row["tinode_uid"] for row in resp.json()}
    assert data[str(alice.id)] is None
    assert data[str(bob.id)] == "usrbobUid12345"

    resp = await client.post(
        "/api/v1/chat/profiles/resolve",
        json={"tinode_uids": ["usrbobUid12345"]},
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
    monkeypatch,
) -> None:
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

    # 认证桥：被封禁账号拿不到 Tinode 身份。
    from core.config import settings

    bridge = "bridge-token"
    monkeypatch.setattr(settings, "tinode_auth_token", bridge)
    secret = base64.b64encode(f"lkm:{bob.token}".encode()).decode()
    resp = await auth_app_client.post(
        f"/api/v1/auth/internal/tinode/auth?token={bridge}",
        json={"secret": secret},
    )
    assert resp.json() == {"err": "credentials"}

    # 解封后恢复。
    resp = await client.delete(
        f"/api/v1/admin/chat/bans/{bob.id}", headers=_hdr(admin)
    )
    assert resp.json() == {"removed": True}
    resp = await auth_app_client.post(
        f"/api/v1/auth/internal/tinode/auth?token={bridge}",
        json={"secret": secret},
    )
    assert resp.json().get("err") is None
