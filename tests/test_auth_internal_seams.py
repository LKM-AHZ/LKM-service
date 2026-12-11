"""M3.B S2 auth internal 授权/升权/验密 seams 验收。

- 端点 fail-closed：auth_http_token 未配（默认）或错/缺 Bearer → grant/verify-password 均 401，
  此内部写缝不成为公网面。
- 配齐内部 token 后：/auth/internal/grant 按 kind 做 auth 侧单向升权（changed 语义），
  verify-password 校验凭据。升权会 bump token_version（令旧令牌失效）。
- auth 侧的授权原语（grant_exam_unlock/grant_incubation）直接以 service 层覆盖单向提升与幂等。
"""

import uuid

import pytest
from auth.config import settings
from auth.models import AuditLog, Profile, RolePermission, User, UserRole
from auth.security import hashpwd
from auth.service_authz import grant_exam_unlock
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import now_iso
from app.secrets import reveal
from tests.conftest import DB, Client


@pytest.fixture
async def db(auth_db: AsyncSession) -> AsyncSession:
    """auth 内部 seam 用 auth 独立库（User/Profile/token_version 等 auth 表）。"""
    return auth_db


@pytest.fixture(autouse=True)
def _reset_settings_token():
    """每用例后清零 auth_http_token，避免跨用例污染内部缝开关。"""
    yield
    settings.auth_http_token = ""


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {reveal(settings.auth_http_token)}"}


async def _mk_user(
    db: AsyncSession,
    username: str,
    *,
    account_level: str = "normal",
    role: str = "member",
) -> uuid.UUID:
    user = User(
        username=username,
        email=f"{username}@example.com",
        hashed_password=await hashpwd("secretwxyz123"),
        account_level=account_level,
    )
    db.add(user)
    await db.flush()
    db.add(Profile(user_id=user.id, role=role))
    await db.flush()
    return user.id


async def _level(db: AsyncSession, uid: uuid.UUID) -> tuple[str, str, int]:
    row = (
        await db.execute(
            select(User.account_level, Profile.role, User.token_version)
            .outerjoin(Profile, Profile.user_id == User.id)
            .where(User.id == uid)
        )
    ).one()
    return row.account_level, row.role, row.token_version


async def test_internal_seams_fail_closed_without_token(
    auth_front_client: Client, monkeypatch: pytest.MonkeyPatch, db: DB
) -> None:
    """内部写缝未配 token 时 fail-closed(401)——不成为公网面。"""
    monkeypatch.setattr(settings, "auth_http_token", "")
    for path, payload in (
        (
            "/api/v1/auth/internal/grant",
            {"kind": "incubation", "user_id": str(uuid.uuid4())},
        ),
        (
            "/api/v1/auth/internal/verify-password",
            {"username": "bob", "password": "x"},
        ),
        (
            "/api/v1/auth/internal/audit",
            {"action": "review_file"},
        ),
    ):
        r = await auth_front_client.post(path, json=payload)
        assert r.status_code == 401
        r2 = await auth_front_client.post(path, json=payload, headers=_auth_headers())
        assert r2.status_code == 401

    r = await auth_front_client.get("/api/v1/auth/internal/admin-ids")
    assert r.status_code == 401
    r = await auth_front_client.get("/api/v1/auth/internal/admission")
    assert r.status_code == 401
    r = await auth_front_client.get("/api/v1/auth/internal/admission/count")
    assert r.status_code == 401


async def test_internal_admin_ids_lists_only_admins(
    db: DB, auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """admin-ids 只回 account_level=admin 的 id（每日摘要收件人）。"""
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    await _mk_user(db, "plain_user", account_level="normal")
    admin_id = await _mk_user(db, "digest_admin", account_level="admin")

    resp = await auth_front_client.get("/api/v1/auth/internal/admin-ids", headers=_auth_headers())

    assert resp.status_code == 200
    assert resp.json() == {"ids": [str(admin_id)]}


async def test_internal_admission_list_and_decide(
    db: DB, auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """准入内部缝：pending 列表 + approve 落 active。"""
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    admin_id = await _mk_user(db, "admission_admin", account_level="admin")
    pending = User(
        username="admit_me",
        email="admit@example.com",
        hashed_password="x",
        account_level="normal",
        admission_status="pending",
        applied_at=now_iso(),
    )
    db.add(pending)
    await db.flush()

    resp = await auth_front_client.get(
        "/api/v1/auth/internal/admission",
        params={"status": "pending"},
        headers=_auth_headers(),
    )
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert [item["username"] for item in items] == ["admit_me"]
    assert items[0]["email"] == "admit@example.com"

    count = await auth_front_client.get(
        "/api/v1/auth/internal/admission/count",
        params={"status": "pending"},
        headers=_auth_headers(),
    )
    assert count.status_code == 200
    assert count.json() == {"count": 1}

    resp = await auth_front_client.post(
        f"/api/v1/auth/internal/admission/{pending.id}",
        json={
            "action": "approve",
            "reviewer_id": str(admin_id),
            "reason": "资料齐全",
        },
        headers=_auth_headers(),
    )
    assert resp.status_code == 200
    assert resp.json()["admission_status"] == "active"
    await db.commit()
    row = (await db.execute(select(User).where(User.id == pending.id))).scalar_one()
    assert row.admission_status == "active"

    # 再决策一次：已非 pending → 409
    resp = await auth_front_client.post(
        f"/api/v1/auth/internal/admission/{pending.id}",
        json={"action": "reject", "reviewer_id": str(admin_id), "reason": "x"},
        headers=_auth_headers(),
    )
    assert resp.status_code == 409


async def test_internal_audit_writes_row(
    db: DB, auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """内部审计缝：带 user_id 写主体，省略 user_id 写系统动作（可空）。"""
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    uid = await _mk_user(db, "audit_subject")

    r = await auth_front_client.post(
        "/api/v1/auth/internal/audit",
        json={
            "user_id": str(uid),
            "action": "review_file",
            "detail": '{"decision":"approved"}',
            "ip_address": "203.0.113.7",
        },
        headers=_auth_headers(),
    )
    assert r.status_code == 200
    assert r.json() == {"ok": True}

    r2 = await auth_front_client.post(
        "/api/v1/auth/internal/audit",
        json={"action": "system_cleanup", "detail": "no actor"},
        headers=_auth_headers(),
    )
    assert r2.status_code == 200

    await db.commit()
    rows = (
        (
            await db.execute(
                select(AuditLog)
                .where(AuditLog.action.in_(["review_file", "system_cleanup"]))
                .order_by(AuditLog.action)
            )
        )
        .scalars()
        .all()
    )
    assert [row.action for row in rows] == ["review_file", "system_cleanup"]
    assert rows[0].user_id == uid
    assert rows[0].detail == '{"decision":"approved"}'
    assert rows[0].ip_address == "203.0.113.7"
    assert rows[1].user_id is None


async def test_grant_exam_unlock_upgrades_and_bumps_token(
    db: DB, auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """normal/member 用户经 exam_unlock 升到 admin，token_version+1。"""
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    uid = await _mk_user(db, "alice", account_level="normal", role="member")
    await db.commit()

    r = await auth_front_client.post(
        "/api/v1/auth/internal/grant",
        json={
            "kind": "exam_unlock",
            "user_id": str(uid),
            "unlock_level": "admin",
            "unlock_role": "author",
        },
        headers=_auth_headers(),
    )
    # 端点经 override get_session 共享 db；写入需随外部 commit 落库
    await db.commit()
    assert r.status_code == 200
    assert r.json() == {"changed": 1}

    lvl, role, tv = await _level(db, uid)
    assert (lvl, role) == ("admin", "author")
    assert tv == 1


async def test_grant_exam_unlock_is_monotonic_no_downgrade(
    db: DB, auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """单向：已是更低目标不降级（升 admin 后再次请求 normal→no-op，token 不二次 bump）。"""
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    uid = await _mk_user(db, "carol", account_level="normal", role="author")
    await db.commit()

    # 已 author/member-normal，试降级 unlock_level normal / unlock_role member → 无实际动作
    r = await auth_front_client.post(
        "/api/v1/auth/internal/grant",
        json={
            "kind": "exam_unlock",
            "user_id": str(uid),
            "unlock_level": "normal",
            "unlock_role": "member",
        },
        headers=_auth_headers(),
    )
    await db.commit()
    lvl, role, tv = await _level(db, uid)
    assert (lvl, role) == ("normal", "author")
    assert r.json() == {"changed": 0}
    assert tv == 0


async def test_grant_incubation_sets_admin_and_member_role(
    db: DB, auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """纳入成员：level→admin；member role→incubated_member；token bump。"""
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    uid = await _mk_user(db, "dave", account_level="normal", role="member")
    await db.commit()

    r = await auth_front_client.post(
        "/api/v1/auth/internal/grant",
        json={"kind": "incubation", "user_id": str(uid)},
        headers=_auth_headers(),
    )
    await db.commit()
    lvl, role, tv = await _level(db, uid)
    assert r.json() == {"changed": 1}
    assert (lvl, role) == ("admin", "incubated_member")
    assert tv == 1


async def test_verify_password_ok_and_mismatch(
    db: DB, auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """verify-password：正确凭据 true，错误/不存在 false，只读不改行。"""
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    uid = await _mk_user(db, "erin", account_level="normal", role="member")
    await db.commit()

    ok_path = "/api/v1/auth/internal/verify-password"
    good = await auth_front_client.post(
        ok_path,
        json={"username": "erin", "password": "secretwxyz123"},
        headers=_auth_headers(),
    )
    bad = await auth_front_client.post(
        ok_path,
        json={"username": "erin", "password": "wrongpass"},
        headers=_auth_headers(),
    )
    missing = await auth_front_client.post(
        ok_path,
        json={"username": "nobody", "password": "x"},
        headers=_auth_headers(),
    )
    good_body = good.json()
    assert good_body["ok"] is True
    # 校验通过时一并回身份：blog git push 的属主判定需拿 id 与 series.owner_id 比对，
    # 而只读快照缝刻意不含凭证列、走不了那条路。
    assert good_body["user_id"] == str(uid)
    assert good_body["username"] == "erin"
    # 否答时不透身份（不区分「不存在」与「口令错」）
    assert bad.json() == {"ok": False, "user_id": None, "username": None}
    assert missing.json() == {"ok": False, "user_id": None, "username": None}
    lvl, role, tv = await _level(db, uid)
    assert (lvl, role, tv) == ("normal", "member", 0)


# —— 以下为 service 层幂等回归（不经 HTTP），锁定 auth 官方原语语义 ——


async def test_authz_primitives_idempotent(db: DB) -> None:
    """授权原语第二次调用（无更高目标）为 no-op，token_version 不再 bump。"""
    uid = await _mk_user(db, "frank", account_level="admin", role="author")
    await db.commit()
    ch1 = await grant_exam_unlock(db, uid, unlock_level="admin", unlock_role="author")
    assert ch1 == 0  # 已是目标 → 无动作
    lvl, role, tv = await _level(db, uid)
    assert (lvl, role, tv) == ("admin", "author", 0)


async def test_internal_dev_code_disabled_by_default(
    db: DB, auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")

    resp = await auth_front_client.get(
        "/api/v1/auth/internal/dev-code",
        params={"channel": "email", "contact": "dev@example.com"},
        headers=_auth_headers(),
    )

    assert resp.status_code == 404


async def test_internal_dev_code_mints_register_code(
    db: DB, auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    from auth.service_verify import consume_email_code

    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    monkeypatch.setattr(settings, "dev_code_sink", True)

    resp = await auth_front_client.get(
        "/api/v1/auth/internal/dev-code",
        params={"channel": "email", "contact": "Dev@Example.com"},
        headers=_auth_headers(),
    )

    assert resp.status_code == 200
    code = resp.json()["code"]
    assert len(code) == 6
    # contact 归一化后与注册流程的 pending.email 一致，verify 才能消费
    assert await consume_email_code(db, "dev@example.com", code, "register") is True


async def test_internal_authz_returns_session_permissions(
    db: DB, auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    uid = await _mk_user(db, "perm_user", account_level="normal", role="member")
    db.add(
        RolePermission(
            role_name="normal:member", permission="member.comment_create"
        )
    )
    await db.flush()

    resp = await auth_front_client.post(
        "/api/v1/auth/internal/authz",
        json={
            "user_id": str(uid),
            "expect_token_version": 0,
            "iat_ts": None,
        },
        headers=_auth_headers(),
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert "member.comment_create" in body["permissions"]


async def test_internal_authz_permissions_follow_selected_roles(
    db: DB, auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    uid = await _mk_user(db, "selected_user", account_level="normal", role="member")
    db.add_all(
        [
            UserRole(user_id=uid, role_name="normal:columnist"),
            RolePermission(
                role_name="normal:member", permission="member.comment_create"
            ),
            RolePermission(
                role_name="normal:columnist", permission="columns.publish"
            ),
        ]
    )
    await db.flush()

    resp = await auth_front_client.post(
        "/api/v1/auth/internal/authz",
        json={
            "user_id": str(uid),
            "expect_token_version": 0,
            "iat_ts": None,
            "selected_roles": ["normal:member"],
        },
        headers=_auth_headers(),
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["permissions"] == ["member.comment_create"]


async def test_internal_authz_failure_has_no_permissions(
    db: DB, auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    uid = await _mk_user(db, "not_admin", account_level="normal", role="member")

    resp = await auth_front_client.post(
        "/api/v1/auth/internal/authz",
        json={
            "user_id": str(uid),
            "expect_token_version": 0,
            "iat_ts": None,
            "require_admin": True,
        },
        headers=_auth_headers(),
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert "permissions" not in body
