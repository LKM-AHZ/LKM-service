"""活动域（``/pulsar/*``）：在线会话、播放记录、清单/收藏、目录、评价、Bangumi。"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.models import ActivityCatalogItem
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
