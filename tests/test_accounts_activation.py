"""激活进度真值与邀请码消耗：已验证联系方式 / 邀请码激活 / 次数上限。"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.accounts.models import AccountAffiliationSpell
from tests.conftest import DB, AuthUser, Client, auth_user_uid


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


@pytest.mark.asyncio
async def test_activation_uses_verified_contact_from_auth(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    with_contact = await auth_user_uid(
        auth_db, username="withcontact", email="with@x.test"
    )
    without_contact = await auth_user_uid(auth_db, username="withoutcontact")

    activated = await client.get(
        "/api/v1/passport/accounts/me/activation/progress",
        headers=_h(with_contact),
    )
    assert activated.status_code == 200, activated.text
    body = activated.json()
    assert body["is_activated"] is True
    assert body["has_verified_contact"] is True
    assert body["completed_requirement_count"] == 1

    pending = await client.get(
        "/api/v1/passport/accounts/me/activation/progress",
        headers=_h(without_contact),
    )
    assert pending.status_code == 200, pending.text
    assert pending.json()["is_activated"] is False
    assert pending.json()["has_verified_contact"] is False
    # 未消耗邀请码时不能假装「测试已免除」，否则桌面会隐藏邀请码输入区。
    assert pending.json()["tests_bypassed"] is False


@pytest.mark.asyncio
async def test_consume_invite_activates_and_enforces_limits(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    owner = await auth_user_uid(auth_db, username="owner")
    first = await auth_user_uid(auth_db, username="first")
    second = await auth_user_uid(auth_db, username="second")
    db.add(
        AccountAffiliationSpell(
            spell="invite-1",
            type=0,
            account_id=owner.id,
            meta={"max_usages": 1, "skip_tests": True},
        )
    )
    await db.flush()

    consumed = await client.post(
        "/api/v1/stargate/affiliations/registration-invites/consume",
        json={"spell": "invite-1"},
        headers=_h(first),
    )
    assert consumed.status_code == 200, consumed.text
    body = consumed.json()
    assert body["is_activated"] is True
    assert body["activated_at"]
    assert body["usage_count"] == 1

    progress = await client.get(
        "/api/v1/passport/accounts/me/activation/progress",
        headers=_h(first),
    )
    assert progress.json()["is_activated"] is True
    assert progress.json()["tests_bypassed"] is True

    # 同一账号不能重复消耗同一邀请码。
    again = await client.post(
        "/api/v1/stargate/affiliations/registration-invites/consume",
        json={"spell": "invite-1"},
        headers=_h(first),
    )
    assert again.status_code == 409, again.text

    # 次数用尽后其他账号也不能再消耗。
    exhausted = await client.post(
        "/api/v1/stargate/affiliations/registration-invites/consume",
        json={"spell": "invite-1"},
        headers=_h(second),
    )
    assert exhausted.status_code == 409, exhausted.text
