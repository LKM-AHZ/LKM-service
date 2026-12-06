"""活动域（``/pulsar/*``）：在线会话、播放记录、清单/收藏、目录、评价、Bangumi。"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.models import ActivityCatalogItem
from app.modules.interaction import friends_service
from app.modules.interaction.schemas import FRIEND_STATUS_FRIEND
from tests.conftest import AuthUser, Client, auth_user_uid


async def _user(auth_db: AsyncSession, name: str) -> AuthUser:
    return await auth_user_uid(
        auth_db, username=name, nickname=name.title(), role="member"
    )


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


async def test_now_playing_lifecycle(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    created = await client.post(
        "/api/v1/pulsar/sessions/now-playing",
        headers=_h(alice),
        json={"domain": "gaming", "manual_id": "steam", "title": "Elden Ring"},
    )
    assert created.status_code == 200, created.text
    assert created.json()["lease_minutes"] == 5
    assert created.json()["type"] == "gaming"

    listed = await client.get(
        "/api/v1/pulsar/users/alice/now-playing", headers=_h(alice)
    )
    assert [row["title"] for row in listed.json()] == ["Elden Ring"]

    # 同一 manual_id 重发即续租，不产生第二条。
    renewed = await client.post(
        "/api/v1/pulsar/sessions/now-playing",
        headers=_h(alice),
        json={"domain": "gaming", "manual_id": "steam", "title": "Dark Souls"},
    )
    assert renewed.json()["id"] == created.json()["id"]
    assert (
        await client.get(
            "/api/v1/pulsar/users/alice/now-playing", headers=_h(alice)
        )
    ).json()[0]["title"] == "Dark Souls"

    ended = await client.post(
        "/api/v1/pulsar/sessions/end",
        headers=_h(alice),
        json={"manual_id": "steam"},
    )
    assert ended.status_code == 200
    assert (
        await client.get(
            "/api/v1/pulsar/users/alice/now-playing", headers=_h(alice)
        )
    ).json() == []


async def test_scrobbles_stats_and_history(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    posted = await client.post(
        "/api/v1/pulsar/scrobbles",
        headers=_h(alice),
        json={
            "scrobbles": [
                {
                    "domain": "music",
                    "client_name": "Solian",
                    "title": "Song A",
                    "listened_seconds": 120,
                    "duration_seconds": 200,
                },
                {
                    "domain": "video",
                    "client_name": "Solian",
                    "title": "Movie B",
                    "listened_seconds": 3600,
                    "duration_seconds": 7200,
                },
            ]
        },
    )
    assert posted.status_code == 200, posted.text

    history = await client.get(
        "/api/v1/pulsar/users/alice/history", headers=_h(alice)
    )
    assert {row["title"] for row in history.json()} == {"Song A", "Movie B"}
    assert len(history.json()) == 2

    stats = await client.get(
        "/api/v1/pulsar/users/alice/stats", headers=_h(alice)
    )
    body = stats.json()
    assert body["total_scrobbles"] == 2
    assert body["total_seconds"] == 3720
    assert body["domain_breakdown"] == {"music": 1, "video": 1}
    assert body["days_active"] == 1
    assert body["top_creators"] == []


async def test_collections_and_items(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    created = await client.post(
        "/api/v1/pulsar/collections",
        headers=_h(alice),
        json={"name": "Watch later", "domain": "video", "kind": "watchlist"},
    )
    assert created.status_code == 200, created.text
    collection_id = created.json()["id"]

    listed = await client.get(
        "/api/v1/pulsar/collections", headers=_h(alice)
    )
    assert listed.json()[0]["items"] == []

    added = await client.post(
        f"/api/v1/pulsar/collections/{collection_id}/items",
        headers=_h(alice),
        json={"title": "Dune", "status": "plan_to_watch"},
    )
    assert added.status_code == 200, added.text
    item = added.json()
    assert item["catalog_item"]["title"] == "Dune"
    assert item["status"] == "plan_to_watch"

    patched = await client.patch(
        f"/api/v1/pulsar/collections/{collection_id}/items/{item['id']}",
        headers=_h(alice),
        json={"status": "completed", "progress": 100},
    )
    assert patched.json()["status"] == "completed"
    assert patched.json()["progress"] == 100

    detail = await client.get(
        f"/api/v1/pulsar/collections/{collection_id}", headers=_h(alice)
    )
    assert detail.json()["items"][0]["status"] == "completed"

    # 桌面编辑集合走 PUT：空串清空 description/artwork_url。
    renamed = await client.put(
        f"/api/v1/pulsar/collections/{collection_id}",
        headers=_h(alice),
        json={
            "name": "Rewatch",
            "description": "",
            "is_public": False,
            "artwork_url": "",
        },
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Rewatch"
    assert renamed.json()["description"] is None
    assert renamed.json()["is_public"] is False

    removed_item = await client.delete(
        f"/api/v1/pulsar/collections/{collection_id}/items/{item['id']}",
        headers=_h(alice),
    )
    assert removed_item.status_code == 200, removed_item.text
    assert (
        await client.get(
            f"/api/v1/pulsar/collections/{collection_id}", headers=_h(alice)
        )
    ).json()["items"] == []

    removed = await client.delete(
        f"/api/v1/pulsar/collections/{collection_id}", headers=_h(alice)
    )
    assert removed.status_code == 200, removed.text
    assert (
        await client.get(
            f"/api/v1/pulsar/collections/{collection_id}", headers=_h(alice)
        )
    ).status_code == 404


async def test_favourites(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    catalog_id = str(uuid.uuid4())
    saved = await client.put(
        "/api/v1/pulsar/collections/favourites",
        params={"domain": "music"},
        headers=_h(alice),
        json={"catalog_id": catalog_id, "title": "Track", "kind": "track"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["catalog_id"] == catalog_id

    listed = await client.get(
        "/api/v1/pulsar/collections/favourites",
        params={"domain": "music"},
        headers=_h(alice),
    )
    assert listed.json()["items"][0]["catalog_item"]["title"] == "Track"

    removed = await client.delete(
        f"/api/v1/pulsar/collections/favourites/{catalog_id}",
        params={"domain": "music"},
        headers=_h(alice),
    )
    assert removed.status_code == 200
    assert (
        await client.get(
            "/api/v1/pulsar/collections/favourites",
            params={"domain": "music"},
            headers=_h(alice),
        )
    ).json()["items"] == []


async def test_reviews(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    catalog_id = str(uuid.uuid4())
    assert (
        await client.get(
            "/api/v1/pulsar/reviews/me",
            params={"catalog_id": catalog_id},
            headers=_h(alice),
        )
    ).status_code == 404

    saved = await client.put(
        "/api/v1/pulsar/reviews",
        headers=_h(alice),
        json={"catalog_id": catalog_id, "rating": 5, "body": "great"},
    )
    assert saved.status_code == 200, saved.text
    fetched = await client.get(
        "/api/v1/pulsar/reviews/me",
        params={"catalog_id": catalog_id},
        headers=_h(alice),
    )
    assert fetched.json()["rating"] == 5

    removed = await client.delete(
        f"/api/v1/pulsar/reviews/{saved.json()['id']}", headers=_h(alice)
    )
    assert removed.status_code == 200
    assert (
        await client.get(
            "/api/v1/pulsar/reviews/me",
            params={"catalog_id": catalog_id},
            headers=_h(alice),
        )
    ).status_code == 404


async def test_bangumi_defaults_and_patch(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    default = await client.get(
        "/api/v1/pulsar/bangumi/connection", headers=_h(alice)
    )
    assert default.json()["configured"] is False
    assert default.json()["sync_enabled"] is True

    patched = await client.patch(
        "/api/v1/pulsar/bangumi/connection",
        headers=_h(alice),
        json={"sync_enabled": False, "conflict_policy": "local"},
    )
    assert patched.json()["sync_enabled"] is False
    assert patched.json()["conflict_policy"] == "local"

    synced = await client.post(
        "/api/v1/pulsar/bangumi/sync", headers=_h(alice)
    )
    assert synced.json() == {
        "pulled": 0,
        "pushed": 0,
        "removed": 0,
        "conflicts": 0,
        "skipped": 0,
        "failed": 0,
    }


async def test_catalog_search(
    client: Client,
    db: AsyncSession,
    auth_db: AsyncSession,
    auth_seam_realm: None,
) -> None:
    alice = await _user(auth_db, "alice")
    db.add(
        ActivityCatalogItem(
            domain="video",
            provider="tmdb",
            provider_key="693134",
            title="Dune: Part Two",
        )
    )
    await db.flush()

    found = await client.get(
        "/api/v1/pulsar/catalog",
        params={"q": "dune"},
        headers=_h(alice),
    )
    assert [row["title"] for row in found.json()] == ["Dune: Part Two"]

    metadata = await client.get(
        "/api/v1/pulsar/metadata/search",
        params={"q": "dune", "domain": "video"},
        headers=_h(alice),
    )
    assert metadata.json() == found.json()


async def test_catalog_item_detail(
    client: Client,
    db: AsyncSession,
    auth_db: AsyncSession,
    auth_seam_realm: None,
) -> None:
    alice = await _user(auth_db, "alice")
    item = ActivityCatalogItem(
        domain="video",
        provider="tmdb",
        provider_key="693134",
        slug="dune-part-two",
        title="Dune: Part Two",
        duration_seconds=166,
    )
    db.add(item)
    await db.flush()

    by_id = await client.get(
        f"/api/v1/pulsar/catalog/{item.id}", headers=_h(alice)
    )
    assert by_id.status_code == 200, by_id.text
    assert by_id.json()["title"] == "Dune: Part Two"
    assert by_id.json()["duration_seconds"] == 166

    # 外部标识（provider_key / slug）也能定位同一条目。
    by_key = await client.get(
        "/api/v1/pulsar/catalog/693134", headers=_h(alice)
    )
    assert by_key.json()["id"] == str(item.id)
    by_slug = await client.get(
        "/api/v1/pulsar/catalog/dune-part-two", headers=_h(alice)
    )
    assert by_slug.json()["id"] == str(item.id)

    missing = await client.get(
        "/api/v1/pulsar/catalog/does-not-exist", headers=_h(alice)
    )
    assert missing.status_code == 404


async def test_reviews_list_stats_and_friends_filter(
    client: Client,
    db: AsyncSession,
    auth_db: AsyncSession,
    auth_seam_realm: None,
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    carol = await _user(auth_db, "carol")
    catalog_id = "steam:1245620"

    for user, rating, body in (
        (alice, 5, "masterpiece"),
        (bob, 4, "solid"),
        (carol, 4, None),
    ):
        payload: dict[str, object] = {
            "catalog_id": catalog_id,
            "rating": rating,
        }
        if body is not None:
            payload["body"] = body
        saved = await client.put(
            "/api/v1/pulsar/reviews", headers=_h(user), json=payload
        )
        assert saved.status_code == 200, saved.text

    listed = await client.get(
        "/api/v1/pulsar/reviews",
        params={"catalog_id": catalog_id},
        headers=_h(alice),
    )
    assert listed.status_code == 200, listed.text
    assert sorted(row["rating"] for row in listed.json()) == [4, 4, 5]

    page = await client.get(
        "/api/v1/pulsar/reviews",
        params={"catalog_id": catalog_id, "take": 2},
        headers=_h(alice),
    )
    assert len(page.json()) == 2
    rest = await client.get(
        "/api/v1/pulsar/reviews",
        params={"catalog_id": catalog_id, "offset": 2, "take": 2},
        headers=_h(alice),
    )
    assert len(rest.json()) == 1

    # 好友过滤：只回好友的评价，不含自己/陌生人。
    await friends_service.update_status(
        db, alice.id, bob.id, FRIEND_STATUS_FRIEND
    )
    friends_only = await client.get(
        "/api/v1/pulsar/reviews",
        params={"catalog_id": catalog_id, "friends_only": "true"},
        headers=_h(alice),
    )
    assert [row["account_id"] for row in friends_only.json()] == [str(bob.id)]

    # 公开清单的追踪状态计入统计，私有清单不计。
    public_collection = await client.post(
        "/api/v1/pulsar/collections",
        headers=_h(alice),
        json={"name": "Playing", "domain": "gaming"},
    )
    await client.post(
        f"/api/v1/pulsar/collections/{public_collection.json()['id']}/items",
        headers=_h(alice),
        json={"catalog_id": catalog_id, "status": "playing"},
    )
    private_collection = await client.post(
        "/api/v1/pulsar/collections",
        headers=_h(bob),
        json={"name": "Private", "domain": "gaming", "is_public": False},
    )
    await client.post(
        f"/api/v1/pulsar/collections/{private_collection.json()['id']}/items",
        headers=_h(bob),
        json={"catalog_id": catalog_id, "status": "completed"},
    )
    scrobbled = await client.post(
        "/api/v1/pulsar/scrobbles",
        headers=_h(alice),
        json={
            "scrobbles": [
                {
                    "domain": "gaming",
                    "client_name": "Steam",
                    "title": "Elden Ring",
                    "catalog_id": catalog_id,
                }
            ]
        },
    )
    assert scrobbled.status_code == 200, scrobbled.text

    stats = await client.get(
        "/api/v1/pulsar/reviews/stats",
        params={"catalog_id": catalog_id},
        headers=_h(alice),
    )
    assert stats.status_code == 200, stats.text
    body = stats.json()
    assert body["count"] == 3
    assert body["review_count"] == 3
    assert body["distribution"] == {"5": 1, "4": 2}
    assert abs(body["average"] - 13 / 3) < 1e-6
    assert body["status_counts"] == {"playing": 1}
    assert body["tracker_count"] == 1
    assert body["scrobble_count"] == 1

    empty = await client.get(
        "/api/v1/pulsar/reviews/stats",
        params={"catalog_id": "unknown"},
        headers=_h(alice),
    )
    assert empty.json()["count"] == 0
    assert empty.json()["distribution"] == {}
