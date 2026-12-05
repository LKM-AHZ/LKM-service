"""展示徽章激活：只能选已获得里程碑，落 auth profile 并出现在账户资料里。"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.points.models import PointsLedger
from tests.conftest import DB, AuthUser, Client, auth_user_uid


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


async def _level5_user(db: DB, auth_db: AsyncSession) -> AuthUser:
    alice = await auth_user_uid(
        auth_db,
        username="alice",
        email="alice@x.test",
        nickname="Alice",
    )
    # 每 100 经验一级：400 => level 5，刚好解锁 level.5 徽章。
    db.add(
        PointsLedger(
            user_id=alice.id,
            delta=400,
            balance_after=400,
            reason="post",
            ref_type="post",
            ref_id="p1",
        )
    )
    await db.flush()
    return alice


@pytest.mark.asyncio
async def test_activate_badge_persists_and_shows_on_profile(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _level5_user(db, auth_db)

    activated = await client.post(
        "/api/v1/stargate/accounts/me/badges/level.5/active",
        headers=_h(alice),
    )
    assert activated.status_code == 200, activated.text
    badge = activated.json()
    assert badge["id"] == "level.5"
    assert badge["activated_at"]

    badges = await client.get(
        "/api/v1/stargate/accounts/alice/badges", headers=_h(alice)
    )
    assert badges.status_code == 200, badges.text
    rows = {row["id"]: row for row in badges.json()}
    assert rows["level.5"]["activated_at"] == badge["activated_at"]

    me = await client.get("/api/v1/stargate/accounts/me", headers=_h(alice))
    assert me.status_code == 200, me.text
    assert me.json()["profile"]["active_badge"]["id"] == "level.5"

    by_name = await client.get(
        "/api/v1/stargate/accounts/alice", headers=_h(alice)
    )
    assert by_name.json()["profile"]["active_badge"]["id"] == "level.5"


@pytest.mark.asyncio
async def test_activate_badge_rejects_unearned(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _level5_user(db, auth_db)

    resp = await client.post(
        "/api/v1/stargate/accounts/me/badges/level.50/active",
        headers=_h(alice),
    )
    assert resp.status_code == 404, resp.text

    me = await client.get("/api/v1/stargate/accounts/me", headers=_h(alice))
    assert me.json()["profile"]["active_badge"] is None
