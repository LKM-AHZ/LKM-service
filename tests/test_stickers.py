"""贴纸域（``/sphere/stickers`` 兼容面）：包/贴纸 CRUD、拥有权与查找。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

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
        "/api/v1/sphere/publishers/individual",
        headers=_h(user),
        json={"name": name, "nick": name},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _pack(client: Client, user: AuthUser, prefix: str = "cat") -> dict:
    resp = await client.post(
        "/api/v1/sphere/stickers",
        params={"pub": "pub"},
        headers=_h(user),
        json={"name": "Cats", "description": "cat pack", "prefix": prefix},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _sticker(
    client: Client, user: AuthUser, pack_id: str, slug: str = "smile"
) -> dict:
    resp = await client.post(
        f"/api/v1/sphere/stickers/{pack_id}/content",
        headers=_h(user),
        json={"slug": slug, "image_id": str(uuid.uuid4())},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_pack_and_sticker_crud(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await _publisher(client, alice)

    pack = await _pack(client, alice)
    assert pack["prefix"] == "cat"
    assert pack["publisher"]["name"] == "pub"
    assert pack["stickers"] == []

    sticker = await _sticker(client, alice, pack["id"])
    assert sticker["slug"] == "smile"
    assert len(sticker["image"]["id"]) == 36
    assert sticker["order"] == 1

    listing = await client.get("/api/v1/sphere/stickers")
    assert listing.headers["x-total"] == "1"
    assert listing.json()[0]["id"] == pack["id"]

    filtered = await client.get(
        "/api/v1/sphere/stickers", params={"pub": "pub"}
    )
    assert len(filtered.json()) == 1
    searched = await client.get(
        "/api/v1/sphere/stickers", params={"query": "cats"}
    )
    assert len(searched.json()) == 1

    detail = await client.get(f"/api/v1/sphere/stickers/{pack['id']}")
    assert [item["slug"] for item in detail.json()["stickers"]] == ["smile"]

    content = await client.get(
        f"/api/v1/sphere/stickers/{pack['id']}/content"
    )
    assert [item["id"] for item in content.json()] == [sticker["id"]]

    updated = await client.patch(
        f"/api/v1/sphere/stickers/{pack['id']}/content/{sticker['id']}",
        headers=_h(alice),
        json={"name": "Smile", "size": 2, "mode": 1},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Smile"
    assert updated.json()["size"] == 2
    assert updated.json()["mode"] == 1

    second = await _sticker(client, alice, pack["id"], slug="grin")
    await client.patch(
        f"/api/v1/sphere/stickers/{pack['id']}/content/order",
        headers=_h(alice),
        json={
            "items": [
                {"id": second["id"], "order": 0},
                {"id": sticker["id"], "order": 1},
            ]
        },
    )
    reordered = await client.get(
        f"/api/v1/sphere/stickers/{pack['id']}/content"
    )
    assert [item["slug"] for item in reordered.json()] == ["grin", "smile"]

    await client.patch(
        f"/api/v1/sphere/stickers/{pack['id']}/content/batch/rendering-settings",
        headers=_h(alice),
        json={"sticker_ids": [sticker["id"]], "size": 3},
    )
    batch = await client.get(
        f"/api/v1/sphere/stickers/{pack['id']}/content/{sticker['id']}"
    )
    assert batch.json()["size"] == 3

    deleted = await client.delete(
        f"/api/v1/sphere/stickers/{pack['id']}/content/{sticker['id']}",
        headers=_h(alice),
    )
    assert deleted.status_code == 200
    remaining = await client.get(
        f"/api/v1/sphere/stickers/{pack['id']}/content"
    )
    assert [item["slug"] for item in remaining.json()] == ["grin"]


@pytest.mark.asyncio
async def test_pack_requires_membership(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    await _publisher(client, alice)

    resp = await client.post(
        "/api/v1/sphere/stickers",
        params={"pub": "pub"},
        headers=_h(bob),
        json={"name": "Steal", "prefix": "steal"},
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_lookup_by_prefix_and_open(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await _publisher(client, alice)
    pack = await _pack(client, alice, prefix="meow")
    sticker = await _sticker(client, alice, pack["id"], slug="happy")

    by_prefix = await client.get("/api/v1/sphere/stickers/by-prefix/meow")
    assert by_prefix.status_code == 200
    assert by_prefix.json()["id"] == pack["id"]
    assert len(by_prefix.json()["stickers"]) == 1

    looked = await client.get("/api/v1/sphere/stickers/lookup/meow+happy")
    assert looked.status_code == 200
    assert looked.json()["id"] == sticker["id"]
    assert looked.json()["pack"]["prefix"] == "meow"

    by_id = await client.get(f"/api/v1/sphere/stickers/lookup/{sticker['id']}")
    assert by_id.json()["slug"] == "happy"

    opened = await client.get(
        "/api/v1/sphere/stickers/lookup/meow+happy/open",
        follow_redirects=False,
    )
    assert opened.status_code == 302
    assert f"api/v1/files/{sticker['image']['id']}/preview" in (
        opened.headers["location"]
    )

    found = await client.get(
        "/api/v1/sphere/stickers/search", params={"query": "hap"}
    )
    assert [item["slug"] for item in found.json()] == ["happy"]

    missing = await client.get("/api/v1/sphere/stickers/lookup/meow+nope")
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_ownership_flow(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    await _publisher(client, alice)
    pack = await _pack(client, alice)
    await _sticker(client, alice, pack["id"])

    not_owned = await client.get(
        f"/api/v1/sphere/stickers/{pack['id']}/own", headers=_h(bob)
    )
    assert not_owned.status_code == 404

    acquired = await client.post(
        f"/api/v1/sphere/stickers/{pack['id']}/own", headers=_h(bob)
    )
    assert acquired.status_code == 200, acquired.text
    assert acquired.json()["pack_id"] == pack["id"]
    assert acquired.json()["order"] == 1

    owned = await client.get(
        f"/api/v1/sphere/stickers/{pack['id']}/own", headers=_h(bob)
    )
    assert owned.status_code == 200

    mine = await client.get("/api/v1/sphere/stickers/me", headers=_h(bob))
    assert len(mine.json()) == 1
    assert mine.json()[0]["pack"]["prefix"] == "cat"
    assert len(mine.json()[0]["pack"]["stickers"]) == 1

    await client.patch(
        "/api/v1/sphere/stickers/me/order",
        headers=_h(bob),
        json={"items": [{"id": acquired.json()["id"], "order": 5}]},
    )
    mine_after = await client.get(
        "/api/v1/sphere/stickers/me", headers=_h(bob)
    )
    assert mine_after.json()[0]["order"] == 5

    released = await client.delete(
        f"/api/v1/sphere/stickers/{pack['id']}/own", headers=_h(bob)
    )
    assert released.status_code == 200
    assert (
        await client.get("/api/v1/sphere/stickers/me", headers=_h(bob))
    ).json() == []


@pytest.mark.asyncio
async def test_delete_pack_hides_stickers(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await _publisher(client, alice)
    pack = await _pack(client, alice)
    await _sticker(client, alice, pack["id"])

    deleted = await client.delete(
        f"/api/v1/sphere/stickers/{pack['id']}", headers=_h(alice)
    )
    assert deleted.status_code == 200
    assert (await client.get("/api/v1/sphere/stickers")).json() == []
    assert (
        await client.get(f"/api/v1/sphere/stickers/{pack['id']}")
    ).status_code == 404
