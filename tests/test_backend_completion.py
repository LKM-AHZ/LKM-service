"""Regression checks for formerly empty compatibility endpoints."""

import datetime
import uuid

import httpx
import pytest
from sqlalchemy import select

from app.db.base import now_iso
from app.modules.accounts import landing
from app.modules.accounts.models import AccountNfcTag, LandingAsset
from app.modules.accounts.service import scan_result
from app.modules.activity import bangumi
from app.modules.activity.models import ActivityCollectionItem, ActivityScrobble
from app.modules.activity.service import stats
from app.modules.interaction.models import FriendRelationship


async def test_landing_manifest_respects_enabled_and_period(db):
    now = now_iso()
    for index, extra in enumerate(
        (
            {},
            {"enabled": False},
            {"starts_at": now + datetime.timedelta(days=1)},
            {"ends_at": now - datetime.timedelta(days=1)},
        )
    ):
        value = landing.LandingAssetIn(url="https://example.test/image.png", **extra)
        db.add(
            LandingAsset(
                data=value.model_dump(mode="json"),
                enabled=value.enabled,
                position=index,
            )
        )
    await db.flush()
    assert len((await landing.manifest(db))["assets"]) == 1
    assert len((await landing.manifest(db, admin=True))["assets"]) == 4
    with pytest.raises(ValueError):
        landing.LandingAssetIn(url="javascript:alert(1)")


async def test_creator_statistics_are_account_and_domain_scoped(db):
    me, other = uuid.uuid4(), uuid.uuid4()
    for owner, domain, name, seconds in (
        (me, "music", "Artist", 10),
        (me, "music", "Artist", 20),
        (me, "video", "Director", 40),
        (other, "music", "Other", 100),
    ):
        db.add(
            ActivityScrobble(
                account_id=owner,
                domain=domain,
                title="track",
                subtitle=name,
                listened_seconds=seconds,
            )
        )
    await db.flush()
    result = await stats(db, me, domain="music")
    assert result["top_creators"] == [{"name": "Artist", "count": 2, "seconds": 30}]


async def test_nfc_scan_uses_viewer_friendship(db, monkeypatch):
    from app.modules.accounts import service

    owner, viewer, stranger = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    async def no_snapshot(*args, **kwargs):
        return None

    monkeypatch.setattr(service, "get_user_snapshot", no_snapshot)
    from app.ports import chat_identity

    async def no_identities(*args, **kwargs):
        return []

    monkeypatch.setattr(chat_identity, "profiles_by_user_ids", no_identities)
    tag = AccountNfcTag(uid="1234", owner_id=owner)
    db.add_all(
        [tag, FriendRelationship(account_id=owner, related_id=viewer, status=100)]
    )
    await db.flush()
    assert (await scan_result(db, tag, "https://example.test/", viewer))[
        "is_friend"
    ] is True
    assert (await scan_result(db, tag, "https://example.test/", stranger))[
        "is_friend"
    ] is False


async def test_bangumi_real_transport_pull_push_and_removal(db, monkeypatch):
    from app.modules.activity.models import ActivityBangumiConnection

    me = uuid.uuid4()
    remote = {
        "subject_id": 42,
        "subject_type": 1,
        "type": 3,
        "rate": 8,
        "comment": "good",
        "ep_status": 2,
        "vol_status": 1,
        "subject": {"name": "Book"},
        "updated_at": "2026-01-01T00:00:00Z",
    }
    writes = []

    def handle(request):
        assert request.headers["Authorization"] == "Bearer token"
        if request.url.path.endswith("/me"):
            return httpx.Response(200, json={"id": 7, "username": "tester"})
        if request.method == "GET":
            return httpx.Response(
                200,
                json={"data": [remote] if remote else [], "total": int(bool(remote))},
            )
        writes.append(request)
        return httpx.Response(204)

    def api(token):
        return httpx.AsyncClient(
            base_url="https://api.bgm.tv/v0/",
            headers={"Authorization": f"Bearer {token}"},
            transport=httpx.MockTransport(handle),
        )

    monkeypatch.setattr(bangumi, "client", api)
    connection = await bangumi.connect(db, me, "token")
    assert connection["linked"] is True
    row = await db.get(ActivityBangumiConnection, me)
    assert "token" not in row.access_token_encrypted
    first = await bangumi.sync(db, me)
    assert first["pulled"] == 1
    second = await bangumi.sync(db, me)
    assert second["skipped"] == 1
    item = await db.scalar(select(ActivityCollectionItem))
    item.rating = 9
    await db.flush()
    pushed = await bangumi.sync(db, me)
    assert pushed["pushed"] == 1
    assert writes
    remote["rate"] = 9
    await bangumi.sync(db, me)
    remote = None
    removed = await bangumi.sync(db, me)
    assert removed["removed"] == 1
    assert await db.scalar(select(ActivityCollectionItem)) is None


async def test_e2ee_fanout_filters_members_devices_and_retries(db, monkeypatch):
    from app.err import BizError
    from app.modules.chat.models import ChatMember, ChatRoom
    from app.modules.e2ee import service
    from app.modules.e2ee.models import (
        E2eeDevice,
        E2eeEnvelope,
        E2eeGroup,
        E2eeGroupDevice,
    )

    alice, bob, outsider = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    db.add(ChatRoom(id="room1", owner_id="alice", public={}))
    await db.flush()
    db.add_all(
        [
            ChatMember(room_id="room1", account_id="alice", user_id=alice),
            ChatMember(room_id="room1", account_id="bob", user_id=bob),
            E2eeGroup(group_id="room:room1", chat_room_id="room1", epoch=0),
        ]
    )
    for user, device, revoked in (
        (alice, "a", None),
        (bob, "b", None),
        (bob, "revoked", now_iso()),
        (outsider, "c", None),
    ):
        db.add(E2eeDevice(account_id=user, device_id=device, revoked_at=revoked))
        db.add(
            E2eeGroupDevice(group_id="room:room1", account_id=user, device_id=device)
        )
    await db.flush()

    async def push(*args):
        return None

    monkeypatch.setattr(service, "_push_e2ee_event", push)
    payload = {
        "client_message_id": "msg1",
        "encryption_meta": {"ciphertext": "encrypted", "epoch": 0},
        "plaintext_envelope": {"body": "DO NOT STORE"},
    }
    assert (await service.message_fanout(db, alice, "a", "room:room1", payload))[
        "delivered"
    ] == 1
    assert (await service.message_fanout(db, alice, "a", "room:room1", payload))[
        "delivered"
    ] == 0
    envelope = await db.scalar(select(E2eeEnvelope))
    assert envelope.recipient_account_id == bob
    assert "DO NOT STORE" not in str(envelope.meta)
    assert await service.pending_envelopes(db, "b", alice) == []
    assert len(await service.pending_envelopes(db, "b", bob)) == 1
    await service.ack_envelope(db, envelope.id, "b", alice)
    assert envelope.acked_at is None
    with pytest.raises(BizError):
        await service.message_fanout(db, outsider, "c", "room:room1", payload)


async def test_autocomplete_returns_user_and_emote(
    db, auth_db, auth_seam_realm, monkeypatch
):
    from app.modules.organizations.models import Organization
    from app.modules.posts import service
    from app.modules.stickers.models import Sticker, StickerPack
    from app.ports import chat_identity
    from tests.conftest import auth_user_uid

    user_id = (await auth_user_uid(auth_db, username="alice")).id

    async def users(*args, **kwargs):
        return [{"user_id": str(user_id), "username": "alice"}]

    async def snapshots(*args, **kwargs):
        return {}

    monkeypatch.setattr(chat_identity, "search_users", users)
    monkeypatch.setattr(service, "get_user_snapshot_batch", snapshots)
    publisher = Organization(name="testpub", nick="Test")
    db.add(publisher)
    await db.flush()
    pack = StickerPack(organization_id=publisher.id, name="Emotes", prefix="test")
    db.add(pack)
    await db.flush()
    db.add(Sticker(pack_id=pack.id, slug="smile", image_id=uuid.uuid4(), mode=1))
    await db.flush()
    matches = await service.autocomplete(db, "@alice", "https://example.test/")
    assert matches[0]["type"] == "user"
    assert matches[0]["data"]["id"] == str(user_id)
    matches = await service.autocomplete(db, ":test+sm", "https://example.test/")
    assert matches[0]["keyword"] == ":test+smile:"
    assert matches[0]["data"]["mode"] == 1


async def test_landing_admin_api_requires_admin_and_persists(
    client, auth_db, auth_seam_realm
):
    from tests.conftest import auth_user_uid

    admin = await auth_user_uid(
        auth_db, username="operator", account_level="admin", role="admin"
    )
    user = await auth_user_uid(
        auth_db, username="reader", account_level="normal", role="member"
    )
    path = f"/api/v1/stargate/admin/landing/{uuid.uuid4()}"
    data = {"url": "https://example.test/image.png", "orientation": "landscape"}
    response = await client.put(
        path, json=data, headers={"Authorization": f"Bearer {user.token}"}
    )
    assert response.status_code == 403
    headers = {"Authorization": f"Bearer {admin.token}"}
    response = await client.put(path, json=data, headers=headers)
    assert response.status_code == 200, response.text
    public = await client.get("/api/v1/stargate/landing")
    assert len(public.json()["assets"]) == 1
    response = await client.delete(path, headers=headers)
    assert response.status_code == 200, response.text
    assert (await client.get("/api/v1/stargate/landing")).json()["assets"] == []
