"""desktop 账户读面 Stargate 兼容：``/stargate/accounts/me`` 的 SnAccount 形状。"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.points.models import PointsLedger
from tests.conftest import DB, AuthUser, Client, auth_user_uid


async def _user(auth_db: AsyncSession, name: str, **kw) -> AuthUser:
    return await auth_user_uid(
        auth_db,
        username=name,
        email=f"{name}@x.test",
        nickname=name.title(),
        account_level="normal",
        role="member",
        **kw,
    )


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


@pytest.mark.asyncio
async def test_me_returns_sn_account_shape(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")

    resp = await client.get("/api/v1/stargate/accounts/me", headers=_h(alice))
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["id"] == str(alice.id)
    assert body["name"] == "alice"
    assert body["nick"] == "Alice"
    assert body["is_superuser"] is False
    assert body["profile"]["id"] == str(alice.id)
    assert body["profile"]["picture"] is None
    assert body["profile"]["bio"] == ""
    assert body["profile"]["experience"] == 0
    assert body["profile"]["leveling_progress"] == 0.0
    assert body["badges"] == []
    assert body["contacts"] == []


@pytest.mark.asyncio
async def test_by_username_and_missing(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")

    resp = await client.get(
        "/api/v1/stargate/accounts/alice", headers=_h(alice)
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == str(alice.id)
    assert body["name"] == "alice"
    assert body["nick"] == "Alice"

    missing = await client.get(
        "/api/v1/stargate/accounts/nobody", headers=_h(alice)
    )
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_experience_from_earned_points(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    # 累计获得 150（两条正向），一条消费 -50 不应抵扣经验。
    db.add_all(
        [
            PointsLedger(
                user_id=alice.id,
                delta=100,
                balance_after=100,
                reason="post",
                ref_type="post",
                ref_id="p1",
            ),
            PointsLedger(
                user_id=alice.id,
                delta=50,
                balance_after=150,
                reason="comment",
                ref_type="comment",
                ref_id="c1",
            ),
            PointsLedger(
                user_id=alice.id,
                delta=-50,
                balance_after=100,
                reason="exchange",
                ref_type="exchange",
                ref_id="e1",
            ),
        ]
    )
    await db.flush()

    resp = await client.get("/api/v1/stargate/accounts/me", headers=_h(alice))
    assert resp.status_code == 200, resp.text
    profile = resp.json()["profile"]
    assert profile["experience"] == 150
    assert profile["level"] == 2
    assert profile["leveling_progress"] == 0.5

    history = await client.get(
        "/api/v1/stargate/accounts/me/leveling", headers=_h(alice)
    )
    assert history.status_code == 200, history.text
    assert history.headers["x-total"] == "2"
    assert {item["delta"] for item in history.json()} == {100, 50}
    assert history.json()[0]["bonus_multiplier"] == 1.0
    assert history.json()[0]["reason_type"] in {"post", "comment"}


@pytest.mark.asyncio
async def test_me_requires_auth(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    resp = await client.get("/api/v1/stargate/accounts/me")
    assert resp.status_code in (401, 403)


@pytest.mark.asyncio
async def test_landing_assets_empty_manifest(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    # 启动页素材：无云端配置时返回空 assets（桌面回退内置素材），登录前也放行。
    resp = await client.get("/api/v1/stargate/landing")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"assets": []}
