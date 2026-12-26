"""发布者域（创作者中心）HTTP 兼容面：发布者/成员/邀请/订阅/开关/域名/标签/统计。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.content.models import Board, ContentItem, ContentStatus, ContentType
from app.modules.organizations import service as publisher_service
from app.modules.posts.models import Post, PostReaction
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


async def _create_publisher(
    client: Client, user: AuthUser, name: str = "alicepub"
) -> dict:
    resp = await client.post(
        "/api/v1/sphere/organizations",
        headers=_h(user),
        json={"name": name, "nick": "Alice Pub", "bio": "bio"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _publish(
    db: AsyncSession,
    author: AuthUser,
    *,
    like_count: int = 0,
) -> uuid.UUID:
    board = Board(
        slug=f"b-{uuid.uuid4().hex[:8]}",
        title="board",
        description="",
        status="active",
    )
    db.add(board)
    await db.flush()
    item = ContentItem(
        content_type=ContentType.DISCUSSION,
        board_id=board.id,
        author_id=author.id,
        title="post",
        content="body",
        status=ContentStatus.PUBLISHED,
        like_count=like_count,
    )
    db.add(item)
    await db.flush()
    return item.id


@pytest.mark.asyncio
async def test_publisher_create_list_and_stats(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")

    created = await _create_publisher(client, alice)
    assert created["name"] == "alicepub"
    assert created["type"] == 1

    alice_list = await client.get("/api/v1/sphere/organizations", headers=_h(alice))
    assert [p["name"] for p in alice_list.json()] == ["alicepub"]
    bob_list = await client.get("/api/v1/sphere/organizations", headers=_h(bob))
    assert bob_list.json() == []

    quota = await client.get("/api/v1/sphere/organizations/quota", headers=_h(alice))
    assert quota.json()["used"] == 1
    assert quota.json()["remaining"] == 2

    await _publish(db, alice, like_count=3)
    # 点踩来自帖子表情（content_items 无 dislike），按成员账号名下帖子统计。
    post = Post(
        organization_id=uuid.UUID(created["id"]),
        account_id=alice.id,
        content="downvoted",
    )
    db.add(post)
    await db.flush()
    db.add(
        PostReaction(
            post_id=post.id,
            account_id=bob.id,
            symbol="thumb_down",
            attitude=2,
        )
    )
    await db.flush()

    stats = await client.get(
        "/api/v1/sphere/organizations/alicepub/stats", headers=_h(alice)
    )
    assert stats.json() == {
        "posts_created": 1,
        "sticker_packs_created": 0,
        "stickers_created": 0,
        "upvote_received": 3,
        "downvote_received": 1,
    }

    heatmap = await client.get(
        "/api/v1/sphere/organizations/alicepub/heatmap", headers=_h(alice)
    )
    assert heatmap.status_code == 200
    assert sum(item["count"] for item in heatmap.json()["items"]) == 1

    rating = await client.get(
        "/api/v1/sphere/organizations/alicepub/rating/overview",
        headers=_h(alice),
    )
    assert rating.status_code == 200
    assert rating.json()["rating"] == 3
    assert rating.json()["rank"] == 1

    leaderboard = await client.get(
        "/api/v1/sphere/organizations/leaderboard", headers=_h(alice)
    )
    assert leaderboard.headers["x-total"] == "1"
    assert leaderboard.json()[0]["name"] == "alicepub"


@pytest.mark.asyncio
async def test_member_invite_and_role_flow(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    await _create_publisher(client, alice)

    me = await client.get(
        "/api/v1/sphere/organizations/alicepub/members/me", headers=_h(alice)
    )
    assert me.json()["role"] == 100
    assert me.json()["account"]["nick"] == "Alice"

    invited = await client.post(
        "/api/v1/sphere/organizations/invites/alicepub",
        headers=_h(alice),
        json={"related_user_id": str(bob.id), "role": 0},
    )
    assert invited.status_code == 200

    invites = await client.get("/api/v1/sphere/organizations/invites", headers=_h(bob))
    assert len(invites.json()) == 1
    assert invites.json()[0]["publisher"]["name"] == "alicepub"
    assert invites.json()[0]["joined_at"] is None

    accepted = await client.post(
        "/api/v1/sphere/organizations/invites/alicepub/accept", headers=_h(bob)
    )
    assert accepted.status_code == 200

    members = await client.get(
        "/api/v1/sphere/organizations/alicepub/members", headers=_h(alice)
    )
    assert members.headers["x-total"] == "2"
    assert {m["role"] for m in members.json()} == {0, 100}

    promoted = await client.patch(
        f"/api/v1/sphere/organizations/alicepub/members/{bob.id}/role",
        headers=_h(alice),
        json=50,
    )
    assert promoted.status_code == 200

    # 管理者不能给自己或他人转成所有者（所有权只能由所有者转让）。
    escalate = await client.patch(
        f"/api/v1/sphere/organizations/alicepub/members/{bob.id}/role",
        headers=_h(bob),
        json=100,
    )
    assert escalate.status_code == 403

    # 非成员既看不到成员列表，也不能操作。
    carol = await _user(auth_db, "carol")
    forbidden = await client.get(
        "/api/v1/sphere/organizations/alicepub/members", headers=_h(carol)
    )
    assert forbidden.status_code == 403

    left = await client.delete(
        "/api/v1/sphere/organizations/alicepub/members/me", headers=_h(bob)
    )
    assert left.status_code == 200


@pytest.mark.asyncio
async def test_subscriptions_and_gatekept_follow_requests(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    await _create_publisher(client, alice)

    subscribed = await client.post(
        "/api/v1/sphere/organizations/alicepub/subscribe", headers=_h(bob)
    )
    assert subscribed.json()["status"] == "active"

    subscribers = await client.get(
        "/api/v1/sphere/organizations/alicepub/subscribers", headers=_h(alice)
    )
    assert subscribers.headers["x-total"] == "1"
    assert subscribers.json()[0]["account"]["id"] == str(bob.id)

    await client.post(
        "/api/v1/sphere/organizations/alicepub/features",
        headers=_h(alice),
        json={"flag": "followRequiresApproval"},
    )
    features = await client.get(
        "/api/v1/sphere/organizations/alicepub/features", headers=_h(alice)
    )
    assert features.json() == {
        "followRequiresApproval": True,
        "postsRequireFollow": False,
    }

    await client.post(
        "/api/v1/sphere/organizations/alicepub/unsubscribe", headers=_h(bob)
    )
    pending = await client.post(
        "/api/v1/sphere/organizations/alicepub/subscribe", headers=_h(bob)
    )
    assert pending.json()["status"] == "pending"

    requests = await client.get(
        "/api/v1/sphere/organizations/alicepub/subscription/requests",
        headers=_h(alice),
    )
    [request] = requests.json()
    approved = await client.post(
        "/api/v1/sphere/organizations/alicepub/subscription/requests/"
        f"{request['id']}/approve",
        headers=_h(alice),
    )
    assert approved.status_code == 200

    status = await client.get(
        "/api/v1/sphere/organizations/alicepub/subscription", headers=_h(bob)
    )
    assert status.json()["status"] == "active"


@pytest.mark.asyncio
async def test_domains_and_tags(
    db: DB,
    auth_db: AsyncSession,
    client: Client,
    auth_seam_realm: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice = await _user(auth_db, "alice")
    await _create_publisher(client, alice)

    async def _fake_fetch(domain: str) -> str:
        assert domain == "example.com"
        return "other\nalicepub\n"

    monkeypatch.setattr(publisher_service, "_fetch_well_known", _fake_fetch)

    added = await client.post(
        "/api/v1/sphere/organizations/alicepub/domains",
        headers=_h(alice),
        json={"domain": "example.com"},
    )
    assert added.status_code == 200
    domain_id = added.json()["id"]

    rechecked = await client.post(
        f"/api/v1/sphere/organizations/alicepub/domains/{domain_id}/recheck",
        headers=_h(alice),
    )
    assert rechecked.json()["status"] == 1

    domains = await client.get(
        "/api/v1/sphere/organizations/alicepub/domains", headers=_h(alice)
    )
    assert [d["domain"] for d in domains.json()] == ["example.com"]

    created_tag = await client.post(
        "/api/v1/sphere/posts/tags?org=alicepub",
        headers=_h(alice),
        json={"slug": "flutter", "name": "Flutter"},
    )
    assert created_tag.status_code == 200, created_tag.text
    assert created_tag.json()["owner_publisher_id"] is not None

    quota = await client.get(
        "/api/v1/sphere/posts/tags/quota?org=alicepub", headers=_h(alice)
    )
    assert quota.json()["used"] == 0
    assert quota.json()["records"][0]["slug"] == "flutter"

    protected = await client.patch(
        "/api/v1/sphere/posts/tags/flutter/protect?org=alicepub",
        headers=_h(alice),
        json={"is_protected": True},
    )
    assert protected.json()["is_protected"] is True

    released = await client.post(
        "/api/v1/sphere/posts/tags/flutter/release?org=alicepub",
        headers=_h(alice),
    )
    assert released.json()["owner_publisher_id"] is None


@pytest.mark.asyncio
async def test_subscription_read_status_tracks_published_posts(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    import datetime

    from app.db.base import now_iso

    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    publisher = await _create_publisher(client, alice)
    path = "/api/v1/sphere/organizations/alicepub/subscription/read-status"
    assert (await client.get(path, headers=_h(bob))).status_code == 404
    await client.post(
        "/api/v1/sphere/organizations/alicepub/subscribe", headers=_h(bob)
    )
    empty = (await client.get(path, headers=_h(bob))).json()
    assert empty["latest_content_at"] is None
    assert empty["has_new_content"] is False
    published_at = now_iso() - datetime.timedelta(minutes=1)
    db.add_all(
        [
            Post(
                organization_id=uuid.UUID(publisher["id"]),
                account_id=alice.id,
                content="published",
                published_at=published_at,
            ),
            Post(
                organization_id=uuid.UUID(publisher["id"]),
                account_id=alice.id,
                content="draft",
                drafted_at=now_iso(),
            ),
            Post(
                organization_id=uuid.UUID(publisher["id"]),
                account_id=alice.id,
                content="deleted",
                published_at=now_iso(),
                deleted_at=now_iso(),
            ),
        ]
    )
    await db.flush()
    unread = (await client.get(path, headers=_h(bob))).json()
    assert unread["has_new_content"] is True
    assert datetime.datetime.fromisoformat(unread["latest_content_at"]) == published_at
    read = await client.put(path, headers=_h(bob), json={})
    assert read.status_code == 200, read.text
    assert read.json()["has_new_content"] is False
    assert (await client.get(path, headers=_h(bob))).json()["has_new_content"] is False
    old = (published_at - datetime.timedelta(minutes=1)).isoformat()
    assert (await client.put(path, headers=_h(bob), json={"last_read_at": old})).json()[
        "has_new_content"
    ] is True
    await client.post(
        "/api/v1/sphere/organizations/alicepub/unsubscribe", headers=_h(bob)
    )
    assert (await client.get(path, headers=_h(bob))).status_code == 404
