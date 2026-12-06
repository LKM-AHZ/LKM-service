"""账户增强域（``/stargate/accounts/*`` 等）：看板/状态/信用/日志/处罚/NFC/徽章。"""

from __future__ import annotations

from urllib.parse import quote

from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import AuthUser, Client, auth_user_uid


async def _user(
    auth_db: AsyncSession, name: str, *, role: str = "member"
) -> AuthUser:
    return await auth_user_uid(
        auth_db, username=name, nickname=name.title(), role=role
    )


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


async def test_board_round_trip(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    empty = await client.get("/api/v1/stargate/accounts/me/board", headers=_h(alice))
    assert empty.status_code == 200
    assert empty.json() == []

    items = [
        {"order": 0, "kind": 0, "widget_key": "activity", "is_enabled": True}
    ]
    saved = await client.put(
        "/api/v1/stargate/accounts/me/board", headers=_h(alice), json=items
    )
    assert saved.status_code == 200, saved.text

    public = await client.get(
        "/api/v1/stargate/accounts/alice/board", headers=_h(alice)
    )
    assert public.json() == items

    log = await client.get("/api/v1/stargate/actions", headers=_h(alice))
    assert log.json()[0]["action"] == "board.update"


async def test_status_lifecycle(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    assert (
        await client.get(
            "/api/v1/stargate/accounts/me/statuses", headers=_h(alice)
        )
    ).status_code == 404

    created = await client.post(
        "/api/v1/stargate/accounts/me/statuses",
        headers=_h(alice),
        json={"attitude": 1, "type": 1, "label": "busy"},
    )
    assert created.status_code == 200, created.text
    assert created.json()["label"] == "busy"
    assert created.json()["is_customized"] is True

    patched = await client.patch(
        "/api/v1/stargate/accounts/me/statuses",
        headers=_h(alice),
        json={"label": "writing"},
    )
    assert patched.json()["label"] == "writing"
    assert patched.json()["type"] == 1

    public = await client.get(
        "/api/v1/stargate/accounts/alice/statuses"
    )
    assert public.json()["label"] == "writing"

    deleted = await client.delete(
        "/api/v1/stargate/accounts/me/statuses", headers=_h(alice)
    )
    assert deleted.status_code == 200
    assert (
        await client.get(
            "/api/v1/stargate/accounts/me/statuses", headers=_h(alice)
        )
    ).status_code == 404


async def test_credits_and_punishment_reduction(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    admin = await _user(auth_db, "root", role="admin")

    balance = await client.get(
        "/api/v1/stargate/accounts/me/credits", headers=_h(alice)
    )
    assert balance.json() == 100.0

    created = await client.post(
        "/api/v1/stargate/admin/accounts/alice/punishments",
        headers=_h(admin),
        json={"reason": "spam", "type": 3, "social_credit_reduction": 5},
    )
    assert created.status_code == 200, created.text
    assert created.json()["account_id"] == str(alice.id)

    after = await client.get(
        "/api/v1/stargate/accounts/me/credits", headers=_h(alice)
    )
    assert after.json() == 95.0
    history = await client.get(
        "/api/v1/stargate/accounts/me/credits/history", headers=_h(alice)
    )
    assert history.headers["x-total"] == "1"
    assert history.json()[0]["delta"] == -5.0

    listing = await client.get(
        "/api/v1/stargate/accounts/alice/punishments", headers=_h(alice)
    )
    assert listing.headers["x-total"] == "1"
    overview = await client.get(
        "/api/v1/stargate/accounts/alice/punishments/overview",
        headers=_h(alice),
    )
    assert overview.json()["reason"] == "spam"


async def test_punishment_requires_admin(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    resp = await client.post(
        "/api/v1/stargate/admin/accounts/alice/punishments",
        headers=_h(alice),
        json={"reason": "x", "type": 0},
    )
    assert resp.status_code == 200 or resp.status_code == 403
    assert resp.json()["code"] != 0


async def test_contacts_and_connections(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    added = await client.post(
        "/api/v1/stargate/contacts",
        headers=_h(alice),
        json={"type": 0, "content": "a@example.test"},
    )
    assert added.status_code == 200, added.text
    contact_id = added.json()["id"]

    listed = await client.get("/api/v1/stargate/contacts", headers=_h(alice))
    assert [row["id"] for row in listed.json()] == [contact_id]

    made_public = await client.post(
        f"/api/v1/stargate/contacts/{contact_id}/public", headers=_h(alice)
    )
    assert made_public.status_code == 200
    deleted = await client.delete(
        f"/api/v1/stargate/contacts/{contact_id}", headers=_h(alice)
    )
    assert deleted.status_code == 200
    assert (
        await client.get("/api/v1/stargate/contacts", headers=_h(alice))
    ).json() == []


async def test_affiliations_crud(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    admin = await _user(auth_db, "root", role="admin")
    created = await client.post(
        "/api/v1/stargate/affiliations",
        headers=_h(admin),
        json={"spell": "invite-x", "max_usages": 3},
    )
    assert created.status_code == 200, created.text
    spell = created.json()
    assert spell["spell"] == "invite-x"
    assert spell["meta"]["max_usages"] == 3

    listing = await client.get(
        "/api/v1/stargate/affiliations", headers=_h(admin)
    )
    assert listing.headers["x-total"] == "1"

    detail = await client.get(
        f"/api/v1/stargate/affiliations/{spell['id']}", headers=_h(admin)
    )
    assert detail.json()["spell"] == "invite-x"

    await client.delete(
        f"/api/v1/stargate/affiliations/{spell['id']}", headers=_h(admin)
    )
    assert (
        await client.get(
            "/api/v1/stargate/affiliations", headers=_h(admin)
        )
    ).headers["x-total"] == "0"


async def test_nfc_tag_lifecycle(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    created = await client.post(
        "/api/v1/stargate/nfc/tags",
        headers=_h(alice),
        json={"uid": "04aabbcc", "label": "door"},
    )
    assert created.status_code == 200, created.text
    tag = created.json()
    assert tag["uid"] == "04AABBCC"
    assert tag["label"] == "door"

    listed = await client.get(
        "/api/v1/stargate/nfc/tags", headers=_h(alice)
    )
    assert [row["id"] for row in listed.json()] == [tag["id"]]

    scan = await client.get(
        f"/api/v1/stargate/nfc/tags/{tag['id']}", headers=_h(alice)
    )
    assert scan.json()["is_claimed"] is True
    assert scan.json()["account"]["name"] == "alice"

    locked = await client.post(
        f"/api/v1/stargate/nfc/tags/{tag['id']}/lock", headers=_h(alice)
    )
    assert locked.status_code == 200
    refreshed = await client.get(
        "/api/v1/stargate/nfc/tags", headers=_h(alice)
    )
    assert refreshed.json()[0]["is_locked"] is True

    removed = await client.delete(
        f"/api/v1/stargate/nfc/tags/{tag['id']}", headers=_h(alice)
    )
    assert removed.status_code == 200


async def test_badges_manifest(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    manifest = await client.get("/api/v1/.well-known/badges")
    assert manifest.status_code == 200
    assert manifest.json()["badges"][0]["identifier"] == "level.5"

    badges = await client.get(
        "/api/v1/stargate/accounts/alice/badges", headers=_h(alice)
    )
    assert badges.status_code == 200
    assert isinstance(badges.json(), list)


async def test_notable_and_fortune(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    nxt = await client.get(
        "/api/v1/stargate/notable/me/next", headers=_h(alice)
    )
    assert nxt.status_code == 200
    body = nxt.json()
    assert body["local_name"]
    assert body["localizable_key"] in {None, "NewYear", "Christmas"}

    key = quote("cn|2026-12-25|christmas", safe="")
    detail = await client.get(
        f"/api/v1/stargate/accounts/me/calendar/notable-days/{key}",
        headers=_h(alice),
    )
    assert detail.status_code == 200
    assert detail.json()["local_name"] == "圣诞节"
    assert detail.json()["occurrence_key"] == "cn|2026-12-25|christmas"

    fortune = await client.get(
        "/api/v1/stargate/fortune/random", headers=_h(alice)
    )
    assert fortune.json()[0]["language"] == "zh"


async def test_calendar_month_includes_notable_days(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    resp = await client.get(
        "/api/v1/calendar/month",
        params={"year": 2026, "month": 12, "includeNotableDays": True},
        headers=_h(alice),
    )
    assert resp.status_code == 200, resp.text
    rows = resp.json()
    days = {row["date"][:10]: row for row in rows}
    assert "2026-12-25" in days
    assert days["2026-12-25"]["notable_days"][0]["local_name"] == "圣诞节"


async def test_calendar_search_returns_notable_day(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    resp = await client.get(
        "/api/v1/calendar/search",
        params={"query": "圣诞", "notableDayTag": 0},
        headers=_h(alice),
    )
    assert resp.status_code == 200, resp.text
    rows = resp.json()
    assert rows
    assert rows[0]["type"] == 1
    assert rows[0]["notable_day"]["local_name"] == "圣诞节"


async def test_device_reads_do_not_404(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    resp = await client.get("/api/v1/stargate/devices", headers=_h(alice))
    assert resp.status_code == 200
    assert resp.headers["x-total"] == "0"


async def test_account_timeline_service_events(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await client.put(
        "/api/v1/pulsar/reviews",
        headers=_h(alice),
        json={"catalog_id": "steam:1", "rating": 5, "body": "nice"},
    )
    public = await client.post(
        "/api/v1/pulsar/collections",
        headers=_h(alice),
        json={"name": "Playing", "domain": "gaming"},
    )
    await client.post(
        f"/api/v1/pulsar/collections/{public.json()['id']}/items",
        headers=_h(alice),
        json={"catalog_id": "steam:1", "status": "playing"},
    )
    private = await client.post(
        "/api/v1/pulsar/collections",
        headers=_h(alice),
        json={"name": "Private", "domain": "gaming", "is_public": False},
    )
    await client.post(
        f"/api/v1/pulsar/collections/{private.json()['id']}/items",
        headers=_h(alice),
        json={"catalog_id": "steam:2", "status": "completed"},
    )
    await client.post(
        "/api/v1/pulsar/sessions/now-playing",
        headers=_h(alice),
        json={"domain": "gaming", "manual_id": "steam", "title": "Elden Ring"},
    )

    # 未声明能力时只回收活动会话，且会话类型是 1（不是 status 的 0）。
    plain = await client.get("/api/v1/stargate/accounts/alice/timeline")
    assert [item["event_type"] for item in plain.json()] == [1]

    with_caps = await client.get(
        "/api/v1/stargate/accounts/alice/timeline",
        headers={
            **_h(alice),
            "X-Client-Capabilities": "timeline.service-events",
        },
    )
    assert with_caps.status_code == 200, with_caps.text
    assert with_caps.headers["x-total"] == "3"
    body = with_caps.json()
    assert [item["event_type"] for item in body].count(1) == 1

    events = {
        item["event"]["event_type"]: item["event"]
        for item in body
        if item.get("event")
    }
    assert events["work.reviewed"]["payload"] == {
        "catalog_id": "steam:1",
        "rating": 5,
        "body": "nice",
    }
    assert events["work.status_updated"]["payload"]["status"] == "playing"
    assert events["work.reviewed"]["source"] == "pulsar"
    # 私有清单的状态更新不进入公开时间线。
    assert all(
        (item.get("event") or {}).get("payload", {}).get("catalog_id")
        != "steam:2"
        for item in body
    )
