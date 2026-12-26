"""帖子域（``/sphere/posts`` 兼容面）：发帖/列表/回复/反应/收藏/合集/订阅。"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.files.models import FileStatus, LibraryFile
from app.modules.posts.models import Post, PostCategory
from tests.conftest import DB, AuthUser, Client, auth_user_uid


async def _user(auth_db: AsyncSession, name: str) -> AuthUser:
    return await auth_user_uid(
        auth_db,
        username=name,
        email=f"{name}@x.test",
        nickname=name.title(),
        account_level="normal",
        role="member",
    )


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


async def _publisher(client: Client, user: AuthUser, name: str = "pub") -> dict:
    resp = await client.post(
        "/api/v1/sphere/organizations",
        headers=_h(user),
        json={"name": name, "nick": name},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _create_post(
    client: Client,
    user: AuthUser,
    pub: str,
    *,
    content: str = "hello",
    **extra: object,
) -> dict:
    resp = await client.post(
        "/api/v1/sphere/posts",
        params={"org": pub},
        headers=_h(user),
        json={"content": content, **extra},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_post_crud_and_listing(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await _publisher(client, alice)

    created = await _create_post(
        client, alice, "pub", content="first", title="T", categories=["tech"]
    )
    assert created["content"] == "first"
    assert created["publisher"]["name"] == "pub"
    assert created["published_at"] is not None
    assert created["categories"][0]["slug"] == "tech"

    listing = await client.get(
        "/api/v1/sphere/posts", params={"take": 20}
    )
    assert listing.status_code == 200
    assert listing.headers["x-total"] == "1"
    assert listing.json()[0]["id"] == created["id"]

    filtered = await client.get(
        "/api/v1/sphere/posts", params={"categories": "tech"}
    )
    assert len(filtered.json()) == 1
    filtered_none = await client.get(
        "/api/v1/sphere/posts", params={"categories": "other"}
    )
    assert filtered_none.json() == []

    one = await client.get(f"/api/v1/sphere/posts/{created['id']}")
    assert one.status_code == 200
    assert one.json()["title"] == "T"

    updated = await client.patch(
        f"/api/v1/sphere/posts/{created['id']}",
        headers=_h(alice),
        json={"content": "edited"},
    )
    assert updated.status_code == 200
    assert updated.json()["content"] == "edited"
    assert updated.json()["edited_at"] is not None

    deleted = await client.delete(
        f"/api/v1/sphere/posts/{created['id']}", headers=_h(alice)
    )
    assert deleted.status_code == 200
    gone = await client.get(
        "/api/v1/sphere/posts", params={"take": 20}
    )
    assert gone.json() == []


@pytest.mark.asyncio
async def test_post_attachments_and_publisher_images_carry_metadata(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    """兼容面必须回 MIME/尺寸：桌面依 ``mime_type`` 分派图片/文件卡片。"""
    alice = await _user(auth_db, "alice")
    await _publisher(client, alice)
    attachment = LibraryFile(
        uploader_id=alice.id,
        original_name="pic.png",
        stored_name="pic-attachment",
        mime_type="image/png",
        size=321,
        status=FileStatus.APPROVED,
    )
    cover = LibraryFile(
        uploader_id=alice.id,
        original_name="cover.jpg",
        stored_name="publisher-cover",
        mime_type="image/jpeg",
        size=654,
        status=FileStatus.APPROVED,
    )
    db.add_all([attachment, cover])
    await db.commit()

    updated = await client.patch(
        "/api/v1/sphere/organizations/pub",
        headers=_h(alice),
        json={
            "picture_id": str(attachment.id),
            "background_id": str(cover.id),
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["picture"]["mime_type"] == "image/*"
    assert updated.json()["background"]["mime_type"] == "image/*"

    created = await _create_post(
        client, alice, "pub", attachments=[str(attachment.id)]
    )
    got = await client.get(f"/api/v1/sphere/posts/{created['id']}")
    assert got.status_code == 200, got.text
    [ref] = got.json()["attachments"]
    assert ref["id"] == str(attachment.id)
    assert ref["name"] == "pic.png"
    assert ref["mime_type"] == "image/png"
    assert ref["size"] == 321


@pytest.mark.asyncio
async def test_post_listing_order_and_shuffle(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await _publisher(client, alice)
    first = await _create_post(client, alice, "pub", content="first")
    second = await _create_post(client, alice, "pub", content="second")
    third = await _create_post(client, alice, "pub", content="third")

    for post, views in ((first, 5), (second, 40), (third, 1)):
        await db.execute(
            update(Post)
            .where(Post.id == uuid.UUID(post["id"]))
            .values(views_total=views)
        )
    await db.flush()

    desc = await client.get(
        "/api/v1/sphere/posts", params={"order": "views_total"}
    )
    assert [p["id"] for p in desc.json()] == [
        second["id"], first["id"], third["id"]
    ]
    asc = await client.get(
        "/api/v1/sphere/posts", params={"order": "views_total asc"}
    )
    assert [p["id"] for p in asc.json()] == [
        third["id"], first["id"], second["id"]
    ]
    unknown = await client.get(
        "/api/v1/sphere/posts", params={"order": "bogus"}
    )
    # 未知字段回落 created_at desc：后发先至，且不报错。
    assert unknown.status_code == 200
    assert [p["id"] for p in unknown.json()] == [
        third["id"], second["id"], first["id"]
    ]

    shuffled = await client.get(
        "/api/v1/sphere/posts", params={"shuffle": "true"}
    )
    assert shuffled.status_code == 200
    assert shuffled.headers["x-total"] == "3"
    assert {p["id"] for p in shuffled.json()} == {
        first["id"], second["id"], third["id"]
    }

    # 不支持的检索引擎应明确拒绝，不能静默伪装成执行了所选引擎。
    engine = await client.get(
        "/api/v1/sphere/posts", params={"searchEngine": "meilisearch"}
    )
    assert engine.status_code == 422


@pytest.mark.asyncio
async def test_post_requires_publisher_membership(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    await _publisher(client, alice)

    resp = await client.post(
        "/api/v1/sphere/posts",
        params={"org": "pub"},
        headers=_h(bob),
        json={"content": "nope"},
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_cloud_drafts_and_publish(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await _publisher(client, alice)
    drafted_at = datetime.datetime.now(datetime.UTC).isoformat()

    draft = await _create_post(
        client, alice, "pub", content="draft", drafted_at=drafted_at
    )
    assert draft["drafted_at"] is not None
    assert draft["published_at"] is None

    public_list = await client.get("/api/v1/sphere/posts")
    assert public_list.json() == []

    drafts = await client.get(
        "/api/v1/sphere/posts/drafts", headers=_h(alice)
    )
    assert [item["id"] for item in drafts.json()] == [draft["id"]]

    published = await client.post(
        f"/api/v1/sphere/posts/{draft['id']}/publish", headers=_h(alice)
    )
    assert published.status_code == 200
    assert published.json()["drafted_at"] is None
    assert published.json()["published_at"] is not None


@pytest.mark.asyncio
async def test_replies_thread_and_counts(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    await _publisher(client, alice)
    root = await _create_post(client, alice, "pub", content="root")

    reply = await client.post(
        f"/api/v1/sphere/posts/{root['id']}/replies",
        headers=_h(bob),
        json={"content": "reply"},
    )
    assert reply.status_code == 200, reply.text
    reply_body = reply.json()
    assert reply_body["replied_post_id"] == root["id"]
    assert reply_body["threaded_post_id"] == root["id"]

    nested = await client.post(
        f"/api/v1/sphere/posts/{reply_body['id']}/replies",
        headers=_h(alice),
        json={"content": "nested"},
    )
    assert nested.status_code == 200
    assert nested.json()["threaded_post_id"] == root["id"]

    replies = await client.get(
        f"/api/v1/sphere/posts/{root['id']}/replies"
    )
    assert replies.headers["x-total"] == "1"
    assert len(replies.json()) == 1

    threaded = await client.get(
        f"/api/v1/sphere/posts/{root['id']}/replies/threaded"
    )
    assert threaded.status_code == 200
    assert threaded.json()[0]["post"]["content"] == "reply"
    assert threaded.json()[0]["depth"] == 1

    detail = await client.get(f"/api/v1/sphere/posts/{root['id']}")
    assert detail.json()["replies_count"] == 1

    thread = await client.get(
        f"/api/v1/sphere/posts/{nested.json()['id']}/thread"
    )
    assert thread.status_code == 200
    data = thread.json()
    assert data["current"]["post"]["content"] == "nested"
    assert len(data["ancestors"]) == 2


@pytest.mark.asyncio
async def test_reactions_bookmarks_and_boost(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    await _publisher(client, alice)
    post = await _create_post(client, alice, "pub", content="react")

    reacted = await client.post(
        f"/api/v1/sphere/posts/{post['id']}/reactions",
        headers=_h(bob),
        json={"type": "thumb_up"},
    )
    assert reacted.status_code == 200, reacted.text

    reactions = await client.get(
        f"/api/v1/sphere/posts/{post['id']}/reactions",
        params={"symbol": "thumb_up"},
    )
    assert reactions.headers["x-total"] == "1"
    assert reactions.json()[0]["symbol"] == "thumb_up"

    detail = await client.get(
        f"/api/v1/sphere/posts/{post['id']}", headers=_h(bob)
    )
    assert detail.json()["reactions_count"] == {"thumb_up": 1}
    assert detail.json()["reactions_made"] == {"thumb_up": True}
    assert detail.json()["upvotes"] == 1

    await client.delete(
        f"/api/v1/sphere/posts/{post['id']}/reactions", headers=_h(bob)
    )
    detail_after = await client.get(
        f"/api/v1/sphere/posts/{post['id']}", headers=_h(bob)
    )
    assert detail_after.json()["reactions_count"] == {}

    bookmark = await client.post(
        f"/api/v1/sphere/posts/{post['id']}/bookmark", headers=_h(bob)
    )
    assert bookmark.status_code == 200
    bookmarks = await client.get(
        "/api/v1/sphere/posts/bookmarks", headers=_h(bob)
    )
    assert [item["id"] for item in bookmarks.json()] == [post["id"]]
    fetched = await client.get(
        f"/api/v1/sphere/posts/{post['id']}/bookmark", headers=_h(bob)
    )
    assert fetched.status_code == 200

    boosted = await client.post(
        f"/api/v1/sphere/posts/{post['id']}/boost", headers=_h(bob)
    )
    assert boosted.status_code == 200
    boosts = await client.get(f"/api/v1/sphere/posts/{post['id']}/boosts")
    assert boosts.headers["x-total"] == "1"
    assert boosts.json()[0]["account"]["name"] == "bob"


@pytest.mark.asyncio
async def test_pin_feature_and_forwards(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await _publisher(client, alice)
    post = await _create_post(client, alice, "pub", content="pin me")

    pinned = await client.post(
        f"/api/v1/sphere/posts/{post['id']}/pin",
        headers=_h(alice),
        json={"mode": 1},
    )
    assert pinned.status_code == 200
    pinned_list = await client.get(
        "/api/v1/sphere/posts", params={"org": "pub", "pinned": "true"}
    )
    assert len(pinned_list.json()) == 1
    assert pinned_list.json()[0]["pin_mode"] == 1

    forward = await _create_post(
        client, alice, "pub", content="forward", forwarded_post_id=post["id"]
    )
    forwards = await client.get(
        f"/api/v1/sphere/posts/{post['id']}/forwards"
    )
    assert forwards.headers["x-total"] == "1"
    assert forwards.json()[0]["id"] == forward["id"]
    assert forwards.json()[0]["forwarded_post"]["id"] == post["id"]


@pytest.mark.asyncio
async def test_categories_tags_and_subscriptions(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await _publisher(client, alice)
    db.add(PostCategory(slug="tech", name="Tech"))
    await db.flush()
    await _create_post(
        client, alice, "pub", content="x", categories=["tech"], tags=["ai"]
    )

    categories = await client.get("/api/v1/sphere/posts/categories")
    assert categories.status_code == 200
    assert categories.json()[0]["slug"] == "tech"
    assert categories.json()[0]["usage"] == 1

    category = await client.get("/api/v1/sphere/posts/categories/tech")
    assert category.json()["name"] == "Tech"

    tags = await client.get("/api/v1/sphere/posts/tags")
    assert [tag["slug"] for tag in tags.json()] == ["ai"]
    assert tags.json()[0]["usage"] == 1

    # 发帖标签联想按 name/slug 过滤（大小写不敏感）。
    filtered = await client.get(
        "/api/v1/sphere/posts/tags", params={"query": "AI"}
    )
    assert [tag["slug"] for tag in filtered.json()] == ["ai"]
    no_match = await client.get(
        "/api/v1/sphere/posts/tags", params={"query": "rust"}
    )
    assert no_match.json() == []

    subscribed = await client.post(
        "/api/v1/sphere/posts/categories/tech/subscribe", headers=_h(alice)
    )
    assert subscribed.status_code == 200
    status = await client.get(
        "/api/v1/sphere/posts/categories/tech/subscription", headers=_h(alice)
    )
    assert status.json()["category_id"] == "tech"
    mine = await client.get(
        "/api/v1/sphere/categories/subscriptions", headers=_h(alice)
    )
    assert mine.json()[0]["category"]["slug"] == "tech"


@pytest.mark.asyncio
async def test_subscription_live_stats_use_posts(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    await _publisher(client, alice)
    await _create_post(client, alice, "pub", content="new")

    subscribed = await client.post(
        "/api/v1/sphere/organizations/pub/subscribe", headers=_h(bob)
    )
    assert subscribed.status_code == 200, subscribed.text

    subs = await client.get(
        "/api/v1/sphere/organizations/subscriptions",
        params={"order": "latest_posted_at"},
        headers=_h(bob),
    )
    assert subs.status_code == 200
    item = subs.json()[0]
    assert item["latest_content_at"] is not None
    assert item["has_new_content"] is True


@pytest.mark.asyncio
async def test_collections_flow(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await _publisher(client, alice)
    first = await _create_post(client, alice, "pub", content="one")
    second = await _create_post(client, alice, "pub", content="two")

    created = await client.post(
        "/api/v1/sphere/organizations/pub/collections",
        headers=_h(alice),
        json={"slug": "series", "name": "Series"},
    )
    assert created.status_code == 200, created.text
    assert created.json()["slug"] == "series"

    added = await client.post(
        "/api/v1/sphere/organizations/pub/collections/series/posts",
        headers=_h(alice),
        json={"post_ids": [first["id"], second["id"]]},
    )
    assert added.status_code == 200

    posts = await client.get(
        "/api/v1/sphere/organizations/pub/collections/series/posts"
    )
    assert posts.headers["x-total"] == "2"
    assert [item["id"] for item in posts.json()] == [first["id"], second["id"]]

    reordered = await client.put(
        "/api/v1/sphere/organizations/pub/collections/series/posts/reorder",
        headers=_h(alice),
        json={"post_ids": [second["id"], first["id"]]},
    )
    assert reordered.status_code == 200
    posts_after = await client.get(
        "/api/v1/sphere/organizations/pub/collections/series/posts"
    )
    assert [item["id"] for item in posts_after.json()] == [
        second["id"],
        first["id"],
    ]

    prev = await client.get(
        f"/api/v1/sphere/organizations/pub/collections/series/posts/{first['id']}/prev"
    )
    assert prev.status_code == 200
    assert prev.json()["id"] == second["id"]

    removed = await client.delete(
        f"/api/v1/sphere/organizations/pub/collections/series/posts/{second['id']}",
        headers=_h(alice),
    )
    assert removed.status_code == 200
    remaining = await client.get(
        "/api/v1/sphere/organizations/pub/collections/series/posts"
    )
    assert [item["id"] for item in remaining.json()] == [first["id"]]

    deleted = await client.delete(
        "/api/v1/sphere/organizations/pub/collections/series", headers=_h(alice)
    )
    assert deleted.status_code == 200


@pytest.mark.asyncio
async def test_watch_preferences_persist_and_isolate_accounts(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    path = "/api/v1/sphere/posts/watch"
    defaults = (await client.get(path, headers=_h(alice))).json()
    assert [x["source"] for x in defaults] == ["bookmark", "reaction", "reply"]
    updated = await client.put(path, headers=_h(alice), json={"bookmark": {"reactions": False}})
    assert updated.status_code == 200
    assert updated.json()[0]["notify_reactions"] is False
    await client.put(path, headers=_h(alice), json={"reaction": {"edits": False}})
    saved = (await client.get(path, headers=_h(alice))).json()
    assert saved[0]["notify_reactions"] is False
    assert saved[1]["notify_edits"] is False
    assert saved[2] == defaults[2]
    assert (await client.get(path, headers=_h(bob))).json() == defaults
    assert (await client.put(path, headers=_h(alice), json={})).json() == saved
    assert (await client.get(path)).status_code in {401, 403}


@pytest.mark.asyncio
async def test_watch_notifications_respect_source_filters_and_deduplicate(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    from sqlalchemy import select

    from app.modules.notification.models import Notification
    from app.modules.posts import service
    from app.modules.posts.models import PostBookmark, PostReaction
    from app.modules.posts.schemas import WatchUpdate

    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    await _publisher(client, alice)
    item = await _create_post(client, alice, "pub")
    post = await db.get(Post, uuid.UUID(item["id"]))
    assert post is not None
    db.add_all([
        PostBookmark(post_id=post.id, account_id=bob.id),
        PostReaction(post_id=post.id, account_id=bob.id, symbol="like"),
        PostBookmark(post_id=post.id, account_id=alice.id),
    ])
    await db.flush()
    await service.update_watch_preferences(db, bob.id, WatchUpdate.model_validate({
        "bookmark": {"edits": False}, "reaction": {"edits": False}
    }))
    await service.notify_watchers(db, post, alice.id, "edits")
    assert (await db.scalars(select(Notification))).all() == []
    await service.update_watch_preferences(db, bob.id, WatchUpdate.model_validate({
        "reaction": {"edits": True}
    }))
    await service.notify_watchers(db, post, alice.id, "edits")
    rows = (await db.scalars(select(Notification))).all()
    assert len(rows) == 1
    assert rows[0].user_id == bob.id
    assert rows[0].type == "post_watch_activity"
    assert rows[0].payload["event"] == "edits"
    post.visibility = 1
    await service.notify_watchers(db, post, alice.id, "replies")
    assert len((await db.scalars(select(Notification))).all()) == 1


@pytest.mark.asyncio
async def test_personal_signing_coauthors_and_edit_permissions(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    carol = await _user(auth_db, "carol")

    resp = await client.post(
        "/api/v1/sphere/posts",
        headers=_h(alice),
        json={"content": "personal post", "coauthor_ids": [str(bob.id)]},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["publisher"]["type"] == 0
    assert data["publisher"]["id"] == str(alice.id)
    assert data["publisher"]["name"] == "alice"
    assert data["coauthor_ids"] == [str(bob.id)]
    assert [a["id"] for a in data["coauthors"]] == [str(bob.id)]

    # 联合创作者可编辑；无关账号无权。
    edited = await client.patch(
        f"/api/v1/sphere/posts/{data['id']}",
        headers=_h(bob),
        json={"content": "edited by coauthor"},
    )
    assert edited.status_code == 200, edited.text
    forbidden = await client.patch(
        f"/api/v1/sphere/posts/{data['id']}",
        headers=_h(carol),
        json={"content": "nope"},
    )
    assert forbidden.status_code == 403

    # 个人账号按作者过滤可见。
    listing = await client.get(
        "/api/v1/sphere/posts", params={"author": "alice"}
    )
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == [data["id"]]


@pytest.mark.asyncio
async def test_personal_collections_lifecycle(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")

    created = await client.post(
        "/api/v1/sphere/accounts/alice/collections",
        headers=_h(alice),
        json={"slug": "notes", "name": "Notes"},
    )
    assert created.status_code == 200, created.text
    assert created.json()["publisher_id"] == str(alice.id)

    listed = await client.get("/api/v1/sphere/accounts/alice/collections")
    assert [c["slug"] for c in listed.json()] == ["notes"]

    denied = await client.post(
        "/api/v1/sphere/accounts/alice/collections",
        headers=_h(bob),
        json={"slug": "intrude"},
    )
    assert denied.status_code == 403

    post = await client.post(
        "/api/v1/sphere/posts",
        headers=_h(alice),
        json={"content": "in collection"},
    )
    post_id = post.json()["id"]
    added = await client.post(
        "/api/v1/sphere/accounts/alice/collections/notes/posts",
        headers=_h(alice),
        json={"post_id": post_id},
    )
    assert added.status_code == 200
    detail = await client.get(
        "/api/v1/sphere/accounts/alice/collections/notes/posts"
    )
    assert [p["id"] for p in detail.json()] == [post_id]
