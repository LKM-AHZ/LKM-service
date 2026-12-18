"""第三轮补齐：真实身份、证明、事件、检索、热榜与历法回归。"""

import datetime
import uuid
from types import SimpleNamespace

import httpx
import pytest
from auth.models import OnboardingProgress
from auth.models_oauth import OAuthClient
from sqlalchemy import select

from app.db.base import now_iso
from app.err import BizError
from app.modules.accounts import presence
from app.modules.accounts import service as accounts
from app.modules.accounts.models import AccountContact, AccountSocialCreditRecord
from app.modules.accounts.schemas import ContactIn, StatusIn
from app.modules.points import engine
from app.modules.points import service as points
from app.modules.points.models import Achievement, PointsLedger
from app.modules.posts import search
from app.modules.posts import service as posts
from app.modules.posts.models import Post, PostEmbedding, PostFeatured
from app.modules.publisher.models import Publisher, PublisherMember
from app.ports.accounts import account_profiles
from tests.conftest import auth_user_uid


@pytest.fixture(autouse=True)
async def identity_bridge(auth_seam_realm):
    pass


async def user(auth_db, name="alice"):
    return await auth_user_uid(
        auth_db, username=name, email=name + "@x.test", nickname=name.title()
    )


async def post(db, uid, content="quantum science", **kw):
    pub = Publisher(name=uuid.uuid4().hex, nick="Creator", type=0)
    db.add(pub)
    await db.flush()
    db.add(
        PublisherMember(
            publisher_id=pub.id, account_id=uid, role=100, joined_at=now_iso()
        )
    )
    row = Post(
        publisher_id=pub.id,
        account_id=uid,
        content=content,
        published_at=now_iso(),
        **kw,
    )
    db.add(row)
    await db.flush()
    return row


async def test_accounts_are_consistent_across_posts_and_me(db, auth_db, client):
    alice = await user(auth_db)
    await points.reward(db, alice.id, 1555, "earned", "test", "growth")
    db.add(AccountSocialCreditRecord(account_id=alice.id, delta=11, reason_type="test"))
    db.add(
        AccountContact(
            account_id=alice.id, type=0, content="public@x.test", is_public=True
        )
    )
    row = await post(db, alice.id)
    wire = (await posts.serialize_posts(db, [row], alice.id, "http://site/"))[0][
        "author"
    ]
    mine = (
        await client.get(
            "/api/v1/stargate/accounts/me",
            headers={"Authorization": "Bearer " + alice.token},
        )
    ).json()
    assert wire["profile"]["experience"] == mine["profile"]["experience"] == 1555
    assert wire["profile"]["social_credits"] == 111
    assert wire["badges"] and wire["contacts"][0]["content"] == "public@x.test"
    assert (
        wire["created_at"]
        == (await account_profiles(db, [alice.id], ""))[alice.id]["created_at"]
    )
    assert wire["created_at"] != row.created_at


async def test_contact_verification_requires_real_proof(db, auth_db, monkeypatch):
    from app.ports import contact_verification

    alice = await user(auth_db)
    cur = SimpleNamespace(id=alice.id, email=None, phone=None)
    contact = await accounts.add_contact(db, cur, ContactIn(content="second@x.test"))
    calls = []

    async def proof(**payload):
        calls.append(payload)
        if payload["code"] not in (None, "123456"):
            raise BizError(
                __import__("app.err", fromlist=["CommonErr"]).CommonErr.INVALID_INPUT
            )

    monkeypatch.setattr(contact_verification, "verify", proof)
    await accounts.verify_contact(db, cur, contact["id"])
    row = await db.get(AccountContact, uuid.UUID(contact["id"]))
    assert row.verified_at is None
    with pytest.raises(BizError):
        await accounts.update_contact(db, cur, contact["id"], make_primary=True)
    with pytest.raises(BizError):
        await accounts.verify_contact(db, cur, contact["id"], "000000")
    assert row.verified_at is None
    await accounts.verify_contact(db, cur, contact["id"], "123456")
    await accounts.update_contact(
        db, cur, contact["id"], make_primary=True, public=True
    )
    assert row.verified_at is not None and row.is_primary and row.is_public
    assert calls[-1]["contact_id"] == str(row.id)


async def test_auth_bound_contact_preferences_are_persisted(db, auth_db):
    alice = await user(auth_db)
    cur = SimpleNamespace(id=alice.id, email="alice@x.test", phone=None)
    contacts = await accounts.list_contacts(db, cur)
    assert len(contacts) == 1
    uid = contacts[0]["id"]
    await accounts.update_contact(db, cur, "email", public=True)
    again = await accounts.list_contacts(db, cur)
    assert again[0]["id"] == uid and again[0]["is_public"]
    with pytest.raises(BizError):
        await accounts.delete_contact(db, cur, uid)


async def test_feature_award_is_atomic_idempotent_and_exposed(db, auth_db, monkeypatch):
    alice = await user(auth_db)
    row = await post(db, alice.id)
    await posts.feature_post(db, post=row, featured=True)
    await posts.feature_post(db, post=row, featured=True)
    await posts.feature_post(db, post=row, featured=False)
    from app.config import settings

    monkeypatch.setattr(
        settings, "featured_post_reward", settings.featured_post_reward + 9
    )
    await posts.feature_post(db, post=row, featured=True)
    awards = (
        await db.scalars(
            select(PointsLedger).where(PointsLedger.ref_type == "post_featured")
        )
    ).all()
    assert len(awards) == 1 and awards[0].delta > 0
    wire = (await posts.serialize_posts(db, [row], alice.id, ""))[0]
    assert wire["awarded_score"] == awards[0].delta
    await engine.apply_stats_side_effects(db, alice.id, "featured", str(row.id))
    await engine.apply_stats_side_effects(db, alice.id, "featured", str(row.id))


async def test_achievements_read_historical_sources(db, auth_db):
    alice = await user(auth_db)
    db.add(
        Achievement(
            key="onb3",
            name_key="n",
            desc_key="d",
            category="special",
            type="onboarding",
            threshold=1,
        )
    )
    auth_db.add(OnboardingProgress(user_id=alice.id, step=4, completed=True))
    await auth_db.flush()
    row = await post(db, alice.id)
    db.add(PostFeatured(post_id=row.id, featured_at=now_iso()))
    db.add(
        Achievement(
            key="feat3",
            name_key="n",
            desc_key="d",
            category="posting",
            type="featured_count",
            threshold=1,
        )
    )
    await db.flush()
    achievements = await points.list_achievements(db, user_id=alice.id)
    assert all(a.unlocked for a in achievements if a.key in {"onb3", "feat3"})


async def test_fulltext_and_semantic_are_distinct_and_cached(db, auth_db, monkeypatch):
    from app.config import settings

    alice = await user(auth_db)
    a = await post(db, alice.id, "quantum science")
    b = await post(db, alice.id, "a flower in the garden")
    stmt, _ = await search.apply_search(db, select(Post), "quantum", "fulltext")
    assert [r.id for r in (await db.scalars(stmt)).all()] == [a.id]
    monkeypatch.setattr(
        settings, "semantic_embedding_url", "http://embedding.test/v1/embeddings"
    )
    monkeypatch.setattr(settings, "semantic_embedding_model", "test-model")
    batches = []

    async def vectors(texts):
        batches.append(texts)
        return [
            [1.0, 0.0] if ("quantum" in text or text == "physics") else [0.0, 1.0]
            for text in texts
        ]

    monkeypatch.setattr(search, "embed", vectors)
    stmt, relevance = await search.apply_search(db, select(Post), "physics", "semantic")
    assert [r.id for r in (await db.scalars(stmt.order_by(relevance))).all()] == [a.id]
    assert len((await db.scalars(select(PostEmbedding))).all()) == 2
    batches.clear()
    await search.apply_search(db, select(Post), "physics", "semantic")
    assert batches == [["physics"]]
    b.content = "quantum physics"
    await db.flush()
    await search.apply_search(db, select(Post), "physics", "semantic")
    assert len(batches) == 3


async def test_semantic_provider_protocol_and_failure(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "semantic_embedding_url", "http://embedding.test/")

    def response(request):
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 2]}]})

    monkeypatch.setattr(
        search,
        "embedding_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(response)),
    )
    assert await search.embed(["q"]) == [[1, 2]]
    monkeypatch.setattr(
        search,
        "embedding_client",
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json={"data": []})
            )
        ),
    )
    with pytest.raises(BizError):
        await search.embed(["q"])


def test_lunar_qingming_and_published_workday_schedules():
    from app.modules.calendar import notable

    rows = notable.occurrences(2024)
    assert next(day for day, h in rows if h.key == "qingming") == datetime.date(
        2024, 4, 4
    )
    assert next(day for day, h in rows if h.key == "spring_festival") == datetime.date(
        2024, 2, 10
    )
    assert (
        next(h.is_workday for day, h in rows if h.key == "schedule_2024-02-04") is True
    )
    for day, h in rows:
        assert notable.parse_occurrence_key(notable.occurrence_key(day, h)) == (day, h)


async def test_friends_use_idle_and_invisible_status_and_actual_activity(db, auth_db):
    from app.modules.activity.models import ActivitySession
    from app.modules.interaction import friends_service

    alice = await user(auth_db)
    bob = await user(auth_db, "bob")
    await friends_service.send_request(db, alice.id, bob.id)
    await friends_service.accept_request(db, bob.id, alice.id)
    await presence.heartbeat(
        presence.HeartbeatIn(device_id="pc", is_idle=True),
        SimpleNamespace(id=bob.id),
        db,
    )
    await accounts.set_status(db, bob.id, StatusIn(label="Reading"), partial=False)
    db.add(
        ActivitySession(
            account_id=bob.id,
            domain="music",
            title="Song",
            visibility=1,
            lease_expires_at=now_iso() + datetime.timedelta(minutes=5),
        )
    )
    await db.flush()
    data = await friends_service.build_friend_overview(
        db, alice.id, base_url="", include_offline=False
    )
    assert data[0].status.is_idle and data[0].status.label == "Reading"
    assert data[0].activities[0]["title"] == "Song"
    await accounts.set_status(db, bob.id, StatusIn(type=3), partial=False)
    assert (
        await friends_service.build_friend_overview(
            db, alice.id, base_url="", include_offline=False
        )
        == []
    )
    data = await friends_service.build_friend_overview(
        db, alice.id, base_url="", include_offline=True
    )
    assert (
        not data[0].status.is_online
        and not data[0].status.online_devices
        and data[0].activities == []
    )


async def test_hot_ranks_heat_keeps_pages_and_rechecks_deletion(db, auth_db):
    from app.modules.content.models import Board, ContentItem
    from app.modules.feed.service import get_timeline

    alice = await user(auth_db)
    board = Board(slug="hot-third", title="Hot", is_public=True, status="active")
    db.add(board)
    await db.flush()
    old = ContentItem(
        content_type="discussion",
        board_id=board.id,
        author_id=alice.id,
        title="popular",
        content="x",
        status="published",
        created_at=now_iso() - datetime.timedelta(days=2),
        published_at=now_iso() - datetime.timedelta(days=2),
        view_count=1000,
    )
    new = ContentItem(
        content_type="discussion",
        board_id=board.id,
        author_id=alice.id,
        title="recent",
        content="x",
        status="published",
        published_at=now_iso(),
    )
    db.add_all([old, new])
    await db.flush()
    first = await get_timeline(db, user_id=alice.id, mode="hot", cursor=None, limit=1)
    assert first.items[0].id == old.id and first.next_cursor.startswith("hot:")
    second = await get_timeline(
        db, user_id=alice.id, mode="hot", cursor=first.next_cursor, limit=1
    )
    assert second.items[0].id == new.id
    new.deleted_at = now_iso()
    await db.flush()
    assert (
        await get_timeline(
            db, user_id=alice.id, mode="hot", cursor=first.next_cursor, limit=1
        )
    ).items == []
    with pytest.raises(BizError):
        await get_timeline(
            db, user_id=uuid.uuid4(), mode="hot", cursor=first.next_cursor, limit=1
        )


async def test_late_publication_is_found_after_fanout_watermark(db, auth_db):
    from app.modules.content.models import Board, ContentItem
    from app.modules.feed import feed

    alice = await user(auth_db)
    board = Board(slug="late-third", title="Late", is_public=True, status="active")
    db.add(board)
    await db.flush()
    stamp = now_iso()
    row = ContentItem(
        content_type="discussion",
        board_id=board.id,
        author_id=alice.id,
        title="draft then published",
        content="x",
        status="published",
        created_at=stamp - datetime.timedelta(days=10),
        published_at=stamp,
    )
    db.add(row)
    await db.flush()
    result = await feed.SOURCES["discussion"](
        db,
        None,
        None,
        None,
        None,
        10,
        after_time=stamp - datetime.timedelta(minutes=1),
        after_id=None,
    )
    assert result[0].id == row.id and result[0].created_at == stamp


async def test_internal_contact_proof_rejects_wrong_and_reused_codes(
    db, auth_db, monkeypatch
):
    from auth import channels

    sent = []

    class Provider:
        async def send_code(self, contact, code):
            sent.append((contact, code))

    monkeypatch.setattr(channels, "get_email_provider", lambda: Provider())
    alice = await user(auth_db)
    cur = SimpleNamespace(id=alice.id, email=None, phone=None)
    contact = await accounts.add_contact(
        db, cur, ContactIn(content="proof@example.test")
    )
    await accounts.verify_contact(db, cur, contact["id"])
    assert sent and sent[0][0] == "proof@example.test"
    row = await db.get(AccountContact, uuid.UUID(contact["id"]))
    assert row.verified_at is None
    with pytest.raises(BizError):
        await accounts.verify_contact(
            db, cur, contact["id"], "999999" if sent[0][1] != "999999" else "000000"
        )
    await accounts.verify_contact(db, cur, contact["id"], sent[0][1])
    assert row.verified_at is not None
    with pytest.raises(BizError):
        await accounts.verify_contact(db, cur, contact["id"], sent[0][1])


async def test_oauth_grant_type_and_artwork(db, auth_db):
    from auth import oauth_store, service_open

    alice = await user(auth_db)
    client = OAuthClient(
        client_id="third-app",
        name="App",
        redirect_uris=[],
        scopes=["read"],
        public_metadata={"background_id": str(uuid.uuid4())},
    )
    auth_db.add(client)
    await auth_db.flush()
    await service_open.upsert_grant(auth_db, alice.id, client.client_id, ["read"], 1)
    assert await oauth_store.count_user_grants(auth_db, alice.id, app_type=0) == 0
    rows = await oauth_store.list_user_grants(auth_db, alice.id, app_type=1)
    assert (
        rows[0]["type"] == 1
        and rows[0]["background_id"] == client.public_metadata["background_id"]
    )


async def test_new_migrations_roundtrip_old_and_fresh_schemas(db, auth_db):
    import importlib.util
    from pathlib import Path

    import auth
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect

    cases = [
        (
            db,
            Path(__file__).parents[1] / "alembic/versions/0008_post_embeddings.py",
            False,
        ),
        (
            auth_db,
            Path(auth.__file__).parents[1]
            / "alembic/versions/0003_oauth_grant_type.py",
            True,
        ),
    ]
    legacy = AccountContact(
        account_id=uuid.uuid4(),
        type=0,
        content="legacy@example.test",
        verified_at=now_iso(),
        is_primary=True,
    )
    db.add(legacy)
    await db.flush()
    for session, path, idempotent in cases:
        spec = importlib.util.spec_from_file_location("roundtrip_" + path.stem, path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)

        def apply(connection, migration=migration, idempotent=idempotent):
            migration.op = Operations(MigrationContext.configure(connection))
            migration.downgrade()
            migration.upgrade()
            if idempotent:
                migration.upgrade()
                assert "grant_type" in {
                    c["name"] for c in inspect(connection).get_columns("oauth_grants")
                }
            else:
                assert "post_embeddings" in inspect(connection).get_table_names()
                assert "feed_ranking_snapshots" in inspect(connection).get_table_names()

        await (await session.connection()).run_sync(apply)
    await db.refresh(legacy)
    assert legacy.verified_at is None and not legacy.is_primary


async def test_post_metadata_cannot_be_treated_as_account_payload(db, auth_db):
    alice = await user(auth_db)
    meta = {"account": {"id": "not-a-uuid", "name": "n", "nick": "n", "profile": {}}}
    row = await post(db, alice.id, meta=meta)
    result = (await posts.serialize_posts(db, [row], alice.id, ""))[0]
    assert result["meta"] == meta


async def test_semantic_indexes_full_long_documents(db, auth_db, monkeypatch):
    from app.config import settings

    alice = await user(auth_db)
    row = await post(db, alice.id, "a" * 17000 + " tail")
    monkeypatch.setattr(settings, "semantic_embedding_url", "http://embedding.test/")
    monkeypatch.setattr(settings, "semantic_embedding_model", "full-doc")
    seen = []

    async def vectors(texts):
        seen.extend(texts)
        return [[1.0, 1.0] for _ in texts]

    monkeypatch.setattr(search, "embed", vectors)
    await search.apply_search(db, select(Post), "query", "semantic")
    assert any("tail" in text for text in seen)
    assert max(map(len, seen)) <= 2000
    seen.clear()
    row.content += " updated tail"
    await db.flush()
    await search.apply_search(db, select(Post), "query", "semantic")
    assert any("updated tail" in text for text in seen)


async def test_physical_address_can_be_primary_without_fake_verification(db, auth_db):
    alice = await user(auth_db)
    cur = SimpleNamespace(id=alice.id, email=None, phone=None)
    contact = await accounts.add_contact(
        db, cur, ContactIn(type=2, content="Street 1\nBuilding 2")
    )
    await accounts.update_contact(db, cur, contact["id"], make_primary=True)
    row = await db.get(AccountContact, uuid.UUID(contact["id"]))
    assert row.is_primary and row.verified_at is None
    with pytest.raises(BizError):
        await accounts.verify_contact(db, cur, contact["id"])


def test_contact_channels_validate_storage_limits_and_input():
    for type_, content in [
        (0, "x" * 201 + "@example.com"),
        (1, "+" + "1" * 21),
        (1, "++12345"),
        (0, "a@example.com\r\nBcc:x@y.test"),
    ]:
        with pytest.raises(ValueError):
            ContactIn(type=type_, content=content)


async def test_feature_route_requires_admin_and_published_post(db, auth_db, client):
    alice = await user(auth_db)
    row = await post(db, alice.id)
    path = f"/api/v1/sphere/posts/{row.id}/featured"
    denied = await client.put(
        path,
        json={"featured": True},
        headers={"Authorization": "Bearer " + alice.token},
    )
    assert denied.status_code == 403
    assert not (await db.scalars(select(PostFeatured))).all()
    limited = await auth_user_uid(
        auth_db,
        username="limited-curator",
        email="limited@x.test",
        account_level="admin",
        role="admin",
    )
    limited_result = await client.put(
        path,
        json={"featured": True},
        headers={"Authorization": "Bearer " + limited.token},
    )
    assert limited_result.status_code == 403
    admin = await auth_user_uid(
        auth_db,
        username="curator",
        email="curator@x.test",
        account_level="admin",
        role="super_admin",
    )
    from auth.models import RolePermission

    from app.modules.rbac.permissions import Permission

    auth_db.add(
        RolePermission(
            role_name="admin:super_admin",
            permission=Permission.admin_content_review.value,
        )
    )
    await auth_db.flush()
    saved = await client.put(
        path,
        json={"featured": True},
        headers={"Authorization": "Bearer " + admin.token},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["awarded_score"] > 0 and saved.json()["featured_records"]
    row.visibility = 100
    await db.flush()
    with pytest.raises(BizError):
        await posts.feature_post(db, post=row, featured=True)


async def test_legacy_featured_content_advances_the_same_achievement(db, auth_db):
    from app.modules.content.models import Board, ContentItem
    from app.ports.contribution import counts

    alice = await user(auth_db)
    board = Board(
        slug="featured-legacy", title="Legacy", is_public=True, status="active"
    )
    db.add(board)
    await db.flush()
    db.add(
        ContentItem(
            content_type="discussion",
            board_id=board.id,
            author_id=alice.id,
            title="Featured",
            content="x",
            is_featured=True,
            status="published",
        )
    )
    await db.flush()
    assert (await counts(db, alice.id))["featured_count"] == 1


async def test_legacy_feature_event_is_independent_of_search_events(db, monkeypatch):
    from app.config import settings
    from app.modules.content.events import enqueue_content_event
    from app.modules.content.models import ContentItem
    from app.ports import points as point_port

    calls = []

    async def enqueue(*args):
        calls.append(args)

    monkeypatch.setattr(settings, "content_events_enabled", False)
    monkeypatch.setattr(point_port, "enqueue_event", enqueue)
    row = ContentItem(
        id=uuid.uuid4(),
        author_id=uuid.uuid4(),
        content_type="discussion",
        title="Featured",
        content="x",
        status="published",
        is_featured=True,
    )
    assert not await enqueue_content_event(db, row)
    assert calls[0][1:] == (row.author_id, "featured", f"item:{row.id}")


async def test_contact_bridge_requires_explicit_proof_success(monkeypatch):
    from app.ports_http import auth_http
    from app.ports_http.ports_impl import _ContactVerificationImpl

    async def unknown_response(*args, **kwargs):
        return {}

    monkeypatch.setattr(auth_http, "post", unknown_response)
    with pytest.raises(BizError):
        await _ContactVerificationImpl().verify(
            user_id=str(uuid.uuid4()),
            contact_id=str(uuid.uuid4()),
            contact="a@example.test",
            channel="email",
            code="123456",
        )


async def test_contact_delivery_joins_auth_outbox_transaction(auth_db, monkeypatch):
    from auth import channels
    from auth.db import outbox
    from auth.router_messages import ContactVerificationIn, contact_verification

    calls = []

    async def queue(db, key, payload):
        calls.append((db, key, payload))
        return True

    class Provider:
        async def send_code(self, *args):
            raise AssertionError("queued delivery must not block AUTH HTTP")

    monkeypatch.setattr(outbox, "enqueue_outbox", queue)
    monkeypatch.setattr(channels, "get_email_provider", lambda: Provider())
    result = await contact_verification(
        ContactVerificationIn(
            user_id=str(uuid.uuid4()),
            contact_id=str(uuid.uuid4()),
            channel="email",
            contact="queued@example.test",
        ),
        auth_db,
    )
    assert result == {"ok": True}
    assert calls[0][0] is auth_db
    assert calls[0][2]["fn"] == "send_code" and calls[0][2]["args"][:2] == [
        "email",
        "queued@example.test",
    ]
    assert len(calls[0][2]["args"][2]) == 6
