"""E2EE / MLS 控制面（``/stargate/e2ee/mls/*``）：KeyPackage、群组、信封、reshare。"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.e2ee import service as e2ee_service
from tests.conftest import AuthUser, Client, auth_user_uid


async def _user(auth_db: AsyncSession, name: str) -> AuthUser:
    return await auth_user_uid(
        auth_db, username=name, nickname=name.title(), role="member"
    )


def _h(user: AuthUser, device: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {user.token}"}
    if device:
        headers["X-Device-Id"] = device
    return headers


async def test_key_package_pool_is_single_use(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")

    uploaded = await client.put(
        "/api/v1/stargate/e2ee/mls/devices/me/kps",
        headers=_h(alice, "a1"),
        json={"key_package": "kp-1", "device_id": "a1"},
    )
    assert uploaded.status_code == 200, uploaded.text

    taken = await client.get(
        f"/api/v1/stargate/e2ee/mls/keys/{alice.id}/devices",
        headers=_h(bob, "b1"),
    )
    assert taken.json() == [{"device_id": "a1", "key_package": "kp-1"}]

    again = await client.get(
        f"/api/v1/stargate/e2ee/mls/keys/{alice.id}/devices",
        headers=_h(bob, "b1"),
    )
    assert again.json() == []


async def test_ready_and_status(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await client.put(
        "/api/v1/stargate/e2ee/mls/devices/me/kps",
        headers=_h(alice, "a1"),
        json={"key_package": "kp-1", "device_id": "a1"},
    )

    status = await client.get(
        "/api/v1/stargate/e2ee/mls/kp/status", headers=_h(alice, "a1")
    )
    assert status.json()["needs_more_kps"] is True
    assert status.json()["devices_needing_kps"] == [
        {"device_id": "a1", "available_count": 1}
    ]

    ready = await client.get(
        f"/api/v1/stargate/e2ee/mls/users/{alice.id}/ready",
        headers=_h(alice),
    )
    assert ready.json() == {"is_ready": True}

    batch = await client.post(
        "/api/v1/stargate/e2ee/mls/users/ready/batch",
        headers=_h(alice),
        json={"account_ids": [str(alice.id), str(uuid.uuid4())]},
    )
    users = {row["account_id"]: row["is_ready"] for row in batch.json()["users"]}
    assert users[str(alice.id)] is True


async def test_group_bootstrap_ownership_and_groupinfo(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    group = "room:demo"
    first = await client.post(
        f"/api/v1/stargate/e2ee/mls/groups/{group}/bootstrap",
        headers=_h(alice, "a1"),
        json={"epoch": 0, "state_version": 1, "meta": {"bootstrap_device_id": "a1"}},
    )
    assert first.status_code == 200, first.text
    assert first.json()["meta"]["bootstrap_device_id"] == "a1"

    replay = await client.post(
        f"/api/v1/stargate/e2ee/mls/groups/{group}/bootstrap",
        headers=_h(alice, "a2"),
        json={"epoch": 0, "state_version": 1, "meta": {"bootstrap_device_id": "a2"}},
    )
    assert replay.json()["meta"]["bootstrap_device_id"] == "a1"

    uploaded = await client.put(
        f"/api/v1/stargate/e2ee/mls/groups/{group}/groupinfo",
        headers=_h(alice, "a1"),
        json={"group_info": "gi", "ratchet_tree": "rt", "epoch": 2},
    )
    assert uploaded.status_code == 200
    fetched = await client.get(
        f"/api/v1/stargate/e2ee/mls/groups/{group}/groupinfo",
        headers=_h(alice, "a2"),
    )
    assert fetched.json() == {
        "group_info": "gi",
        "ratchet_tree": "rt",
        "epoch": 2,
    }


async def test_welcome_envelope_and_ack(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    group = "room:demo"
    sent = await client.post(
        f"/api/v1/stargate/e2ee/mls/groups/{group}/welcome/fanout",
        headers=_h(alice, "a1"),
        json={
            "recipient_account_id": str(bob.id),
            "payloads": [
                {
                    "recipient_device_id": "b1",
                    "ciphertext": "welcome",
                    "header": "hdr",
                    "client_message_id": "cm1",
                    "meta": {"invited_by": str(alice.id)},
                }
            ],
        },
    )
    assert sent.status_code == 200, sent.text

    pending = await client.get(
        "/api/v1/stargate/e2ee/mls/envelopes/pending", headers=_h(bob, "b1")
    )
    rows = pending.json()
    assert len(rows) == 1
    assert rows[0]["type"] == 5
    assert rows[0]["ciphertext"] == "welcome"

    acked = await client.post(
        f"/api/v1/stargate/e2ee/mls/envelopes/{rows[0]['id']}/ack",
        params={"deviceId": "b1"},
        headers=_h(bob, "b1"),
    )
    assert acked.status_code == 200
    empty = await client.get(
        "/api/v1/stargate/e2ee/mls/envelopes/pending", headers=_h(bob, "b1")
    )
    assert empty.json() == []


async def test_commit_fanout_to_registered_devices(
    client: Client,
    db: AsyncSession,
    auth_db: AsyncSession,
    auth_seam_realm: None,
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    group = "room:demo"
    await e2ee_service.register_group_device(
        db, account_id=bob.id, room_id="demo", device_id="b1", epoch=1
    )
    await db.flush()

    sent = await client.post(
        f"/api/v1/stargate/e2ee/mls/groups/{group}/commit/fanout",
        headers=_h(alice, "a1"),
        json={
            "epoch": 2,
            "ciphertext": "commit",
            "header": "hdr",
            "client_message_id": "cm2",
            "meta": {"reason": "member_add"},
        },
    )
    assert sent.status_code == 200, sent.text

    pending = await client.get(
        "/api/v1/stargate/e2ee/mls/envelopes/pending", headers=_h(bob, "b1")
    )
    assert [row["type"] for row in pending.json()] == [4]
    assert pending.json()[0]["meta"]["epoch"] == 2


async def test_reshare_markers(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    group = "room:demo"
    marked = await client.post(
        f"/api/v1/stargate/e2ee/mls/groups/{group}/reshare-required",
        headers=_h(alice, "a1"),
        json={"target_account_id": str(bob.id), "reason": "room_upgrade_to_mls"},
    )
    assert marked.status_code == 200

    listed = await client.get(
        "/api/v1/stargate/e2ee/mls/devices/me/reshare-required",
        headers=_h(bob, "b1"),
    )
    assert listed.json()[0]["mls_group_id"] == group

    completed = await client.post(
        f"/api/v1/stargate/e2ee/mls/devices/me/reshare-required/{group}/complete",
        headers=_h(bob, "b1"),
    )
    assert completed.status_code == 200
    assert (
        await client.get(
            "/api/v1/stargate/e2ee/mls/devices/me/reshare-required",
            headers=_h(bob, "b1"),
        )
    ).json() == []


async def test_group_reset(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    missing = await client.post(
        "/api/v1/stargate/e2ee/mls/groups/room:none/reset",
        headers=_h(alice, "a1"),
        json={"new_epoch": 0, "state_version": 1, "reason": "upgrade"},
    )
    assert missing.status_code == 404

    group = "room:demo"
    await client.post(
        f"/api/v1/stargate/e2ee/mls/groups/{group}/bootstrap",
        headers=_h(alice, "a1"),
        json={"epoch": 0, "state_version": 1, "meta": {"bootstrap_device_id": "a1"}},
    )
    reset = await client.post(
        f"/api/v1/stargate/e2ee/mls/groups/{group}/reset",
        headers=_h(alice, "a1"),
        json={"new_epoch": 0, "state_version": 2, "reason": "upgrade"},
    )
    assert reset.status_code == 200
    assert (
        await client.get(
            f"/api/v1/stargate/e2ee/mls/groups/{group}/groupinfo",
            headers=_h(alice, "a1"),
        )
    ).status_code == 404
