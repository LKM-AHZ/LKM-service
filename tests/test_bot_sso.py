"""bot 面板 SSO 票据链路验收（面板并入社区后台：同域 ``/bot/`` + 免登）。

三层覆盖：
- **签发原语**（``auth.bot_sso.mint_ticket``）：claims 齐备（aud/type/account_level/jti/TTL），
  非 admin fail-closed 抛 ValueError。
- **auth 内部端点**（``/api/v1/auth/internal/bot-ticket``）：未配内部 token → 401（不成公网面）；
  配齐后 admin → 200 且票据可验；非 admin → 403（跨进程边界独立复核，不信任上游断言）。
- **业务端点**（``/api/v1/admin/bot/sso-ticket``）：无 admin cookie → 403；seam 未启用 → 403
  （后台 fail-closed 语义）；seam 开 + admin cookie 但**缺 ``admin.bot_panel`` 能力点** → 403
  （评审阻断项 R3：admin 会话 ≠ Bot 控制面授权）；有该能力点 → 200，票据 aud/type 正确且能被
  验签；seam 故障（内部读缝不可用）→ 503，绝不返回空票让前端以为「已免登」。
"""

import contextlib
import importlib
import uuid
from collections.abc import Iterator
from typing import Any

import auth.bot_sso as bot_sso
import auth.router_bot_sso  # noqa: F401  # 确保 ROUTERS 已装好 bot-ticket 端点
import jwt
import pytest
from auth import jwt_keys
from auth.bot_sso import (
    BOT_SSO_ACCOUNT_LEVEL,
    BOT_SSO_AUD,
    BOT_SSO_ISSUER,
    BOT_SSO_TTL_SECONDS,
    BOT_SSO_TYPE,
    mint_ticket,
)
from auth.config import settings
from auth.models import User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.admin.deps import COOKIE_NAME, COOKIE_PATH, create_admin_access_token
from tests.conftest import DB, Client, auth_user_uid

_INTERNAL_PATH = "/api/v1/auth/internal/bot-ticket"
_ADMIN_PATH = "/api/v1/admin/bot/sso-ticket"
# 协议值的 env 名映射（LKM_BOT_SSO_* ↔ Settings 字段）由
# ``tests/test_env_single_source.py::test_bot_sso_env_names_map_to_settings`` 钉住。


def _internal_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _decode_ticket(ticket: str, *, audience: str = BOT_SSO_AUD) -> dict[str, object]:
    """用 RS256 公钥验签（唯一算法），校验 aud 后返回 payload。"""
    return jwt.decode(  # type: ignore[arg-type]
        ticket, jwt_keys.public_key(), algorithms=["RS256"], audience=audience
    )


async def _mk_admin(
    auth_db: AsyncSession, uname: str, *, role: str = "super_admin"
) -> User:
    """在 auth realm 造一个 account_level=admin 账号，返回 ORM 行（供铸造后台 cookie）。

    默认角色取 ``super_admin``：``admin.bot_panel`` 默认只授予该复合角色。需要验证
    「无能力点即拒」时传 ``role="member"``（复合角色 ``admin:member`` 没有任何默认授权）。
    """
    au = await auth_user_uid(auth_db, username=uname, account_level="admin", role=role)
    return (await auth_db.execute(select(User).where(User.id == au.id))).scalar_one()


async def _grant_bot_panel(db: DB) -> None:
    """给 ``admin:super_admin`` 授予 bot 面板能力点。

    生产由 auth 启动期种子写入默认授权；测试库是每测克隆的模板库，未跑种子，
    故显式补一行——顺带证明这条授权**真的来自 role_permissions 表**，而不是代码里的等级判断。
    """
    from auth.models import RolePermission

    db.add(RolePermission(role_name="admin:super_admin", permission="admin.bot_panel"))
    await db.commit()


def _set_admin_cookie(client: Client, user: User) -> None:
    client.cookies.set(COOKIE_NAME, create_admin_access_token(user), path=COOKIE_PATH)


@pytest.fixture(autouse=True)
def _reset_internal_token():
    """每用例后清零 auth_http_token，避免跨用例污染内部缝开关。"""
    yield
    settings.auth_http_token = ""


# ─────────────────────── 签发原语 ───────────────────────


async def test_mint_ticket_claims_and_ttl() -> None:
    """票据 claims 齐备：iss/aud/type/account_level/jti/sub，且 exp-iat == TTL。

    claims 取自模块常量（不是字面量）：常量若被误改，这里与消费侧断言会一起红。
    """
    uid = uuid.uuid4()
    ticket, expires_in = mint_ticket(
        sub=str(uid), username="sso_admin", account_level=BOT_SSO_ACCOUNT_LEVEL
    )
    assert expires_in == BOT_SSO_TTL_SECONDS
    payload = _decode_ticket(ticket)
    assert payload["aud"] == BOT_SSO_AUD
    assert payload["iss"] == BOT_SSO_ISSUER
    assert payload["type"] == BOT_SSO_TYPE
    assert payload["account_level"] == BOT_SSO_ACCOUNT_LEVEL
    assert payload["sub"] == str(uid)
    assert payload["username"] == "sso_admin"
    assert payload["jti"]
    assert int(payload["exp"]) - int(payload["iat"]) == BOT_SSO_TTL_SECONDS


# ─────────────────────── 协议常量与环境变量覆盖 ───────────────────────


def test_protocol_defaults_are_pinned() -> None:
    """默认值即两侧（auth 签发 / bot 消费）与部署层（compose 锚点、.env.example）共用的值。

    跨仓/跨部署单元无法共享 import，故默认值只能靠**双方断言**锁死；改这里必须同步
    LKM-bot ``bot/lkm/sso.py`` 与 ``.env.example``（后者另有测试锁部署层）。
    """
    assert BOT_SSO_AUD == "lkm:bot"
    assert BOT_SSO_TYPE == "bot_sso"
    assert BOT_SSO_ISSUER == "lkm-auth"
    assert BOT_SSO_ACCOUNT_LEVEL == "admin"
    assert BOT_SSO_TTL_SECONDS == 60


@contextlib.contextmanager
def _sso_settings(**overrides: object) -> Iterator[Any]:
    """临时改协议相关 Settings 字段，退出时**先复位再 reload 模块**。

    顺序要紧：``auth.bot_sso`` 的常量是**模块级**、在 import 时从 Settings 取值，故若在
    Settings 还带着改值时就 reload，模块会长期停在改后的值（monkeypatch 事后复原 Settings
    也救不回来）——按文件内测试共享同一进程，后续用例就会看到脏常量。
    """
    fields = (
        "bot_sso_audience",
        "bot_sso_type",
        "bot_sso_issuer",
        "bot_sso_account_level",
        "bot_sso_ttl_seconds",
    )
    originals = {f: getattr(settings, f) for f in fields}
    try:
        for field, value in overrides.items():
            setattr(settings, field, value)
        yield importlib.reload(bot_sso)
    finally:
        for field, value in originals.items():
            setattr(settings, field, value)
        importlib.reload(bot_sso)


def test_protocol_values_follow_settings() -> None:
    """五个协议值都跟随 ``Settings``（部署层注入同名 env，§6.5.1 收口后才到达这里）。

    ``Settings`` 的 env 名映射由 ``tests/test_env_single_source.py`` 单独钉住；本测试只验证
    「常量 = Settings 值，且签发票据随之变化」这条链路。
    """
    with _sso_settings(
        bot_sso_audience="lkm:bot-x",
        bot_sso_type="bot_sso_x",
        bot_sso_issuer="auth-x",
        bot_sso_account_level="superadmin",
        bot_sso_ttl_seconds=30,
    ) as reloaded:
        assert reloaded.BOT_SSO_AUD == "lkm:bot-x"
        assert reloaded.BOT_SSO_TYPE == "bot_sso_x"
        assert reloaded.BOT_SSO_ISSUER == "auth-x"
        assert reloaded.BOT_SSO_ACCOUNT_LEVEL == "superadmin"
        assert reloaded.BOT_SSO_TTL_SECONDS == 30

        # 覆盖后的校验路径同样成立：非覆盖值被拒、覆盖值签发成功
        with pytest.raises(ValueError):
            reloaded.mint_ticket(
                sub=str(uuid.uuid4()), username="admin", account_level="admin"
            )
        ticket, ttl = reloaded.mint_ticket(
            sub=str(uuid.uuid4()), username="admin", account_level="superadmin"
        )
        assert ttl == 30
        payload = _decode_ticket(ticket, audience="lkm:bot-x")
        assert payload["iss"] == "auth-x"
        assert payload["type"] == "bot_sso_x"
        assert payload["account_level"] == "superadmin"


def test_ttl_non_positive_falls_back_to_default() -> None:
    """TTL 配了非正值 → 回落默认 60s（宁可默认，也不签出荒谬有效期）。

    非数字的 env 现在由 ``Settings`` 在装配期直接拒绝（fail-fast）；能走到模块里做钳制的
    只剩数值边界，故这里只驱动数值。
    """
    for raw in (0, -5):
        with _sso_settings(bot_sso_ttl_seconds=raw) as reloaded:
            assert reloaded.BOT_SSO_TTL_SECONDS == 60, raw


def test_ttl_is_clamped_to_upper_bound() -> None:
    """TTL 配得再大也被上界钳住。

    票据在 iframe URL query 里明文传递、会进浏览器历史与代理日志，「配错了也不会长期可重放」
    是硬约束——只钳下界挡不住 ``bot_sso_ttl_seconds = 86400`` 这种误配。
    """
    from auth.bot_sso import _TTL_MAX_SECONDS

    with _sso_settings(bot_sso_ttl_seconds=_TTL_MAX_SECONDS + 86400) as reloaded:
        assert reloaded.BOT_SSO_TTL_SECONDS == _TTL_MAX_SECONDS
        # 上界内的值原样生效，不被误钳
        settings.bot_sso_ttl_seconds = _TTL_MAX_SECONDS
        assert importlib.reload(bot_sso).BOT_SSO_TTL_SECONDS == _TTL_MAX_SECONDS


async def test_mint_ticket_rejects_non_admin() -> None:
    """非 admin 铸票直接拒（本票据只用于换 bot 面板管理员会话）。"""
    with pytest.raises(ValueError):
        mint_ticket(
            sub=str(uuid.uuid4()), username="admin", account_level="normal"
        )


async def test_mint_ticket_rejects_empty_subject() -> None:
    with pytest.raises(ValueError):
        mint_ticket(sub="  ", username="admin", account_level="admin")


# ─────────────────────── auth 内部端点 ───────────────────────


async def test_internal_ticket_fail_closed_without_token(
    auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """内部 token 未配置 → 一律 401（此端点不成为公网面）；错 token 同样 401。"""
    monkeypatch.setattr(settings, "auth_http_token", "")
    body = {"user_id": str(uuid.uuid4()), "account_level": "admin"}
    assert (await auth_front_client.post(_INTERNAL_PATH, json=body)).status_code == 401
    assert (
        await auth_front_client.post(_INTERNAL_PATH, json=body, headers=_internal_headers("nope"))
    ).status_code == 401


async def test_internal_ticket_issues_for_admin(
    auth_front_client: Client, auth_db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """配齐内部 token + admin → 200，返回可验签的一次性票据。"""
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    admin = await _mk_admin(auth_db, "internal_ticket_admin")
    resp = await auth_front_client.post(
        _INTERNAL_PATH,
        json={"user_id": str(admin.id), "account_level": "admin"},
        headers=_internal_headers("internal-secret-xyz"),
    )
    assert resp.status_code == 200
    payload = _decode_ticket(resp.json()["ticket"])
    assert payload["sub"] == str(admin.id)
    assert payload["username"] == "internal_ticket_admin"
    assert resp.json()["expires_in"] == BOT_SSO_TTL_SECONDS


async def test_internal_ticket_forbidden_for_non_admin(
    auth_front_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """非 admin → 403（跨进程边界独立复核，不信任上游已裁决的断言）。"""
    monkeypatch.setattr(settings, "auth_http_token", "internal-secret-xyz")
    resp = await auth_front_client.post(
        _INTERNAL_PATH,
        json={"user_id": str(uuid.uuid4()), "account_level": "normal"},
        headers=_internal_headers("internal-secret-xyz"),
    )
    assert resp.status_code == 403


# ─────────────────────── 业务端点 /admin/bot/sso-ticket ───────────────────────


async def test_admin_endpoint_rejects_without_cookie(client: Client) -> None:
    assert (await client.post(_ADMIN_PATH)).status_code == 403


async def test_admin_endpoint_fail_closed_when_seam_off(
    db: DB, client: Client, auth_db: AsyncSession
) -> None:
    """seam 未启用 → 即便带有效 admin cookie 也 403（后台一律 fail-closed）。"""
    _set_admin_cookie(client, await _mk_admin(auth_db, "bot_seam_off_admin"))
    assert (await client.post(_ADMIN_PATH)).status_code == 403


async def test_admin_endpoint_issues_ticket_for_admin(
    db: DB, client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    """seam 开 + admin cookie → 200，票据 aud/type/sub 正确（可直接喂给 bot 面板）。"""
    admin = await _mk_admin(auth_db, "bot_ticket_admin")
    await _grant_bot_panel(auth_db)
    _set_admin_cookie(client, admin)

    resp = await client.post(_ADMIN_PATH)
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["expires_in"] == BOT_SSO_TTL_SECONDS
    payload = _decode_ticket(body["data"]["ticket"])
    assert payload["sub"] == str(admin.id)
    assert payload["type"] == BOT_SSO_TYPE
    assert payload["account_level"] == BOT_SSO_ACCOUNT_LEVEL


async def test_admin_endpoint_reports_unavailable_on_seam_failure(
    db: DB,
    client: Client,
    auth_db: AsyncSession,
    auth_seam_realm: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """内部铸票缝不可用 → 503（不返回空票；发不出票只是需要手动登录，但必须让运维看见）。"""
    from app.ports_http import auth_http
    from app.ports_http.ports_impl import _UsersImpl

    async def _boom(*_: object, **__: object) -> dict[str, object]:
        raise auth_http.AuthHttpUnavailable("auth down")

    # service 侧铸票经 auth HTTP 端口（不是 auth.user_http）。
    monkeypatch.setattr(_UsersImpl, "mint_bot_sso_ticket", _boom)
    await _grant_bot_panel(auth_db)
    _set_admin_cookie(client, await _mk_admin(auth_db, "bot_ticket_broken"))

    resp = await client.post(_ADMIN_PATH)
    assert resp.status_code == 503


async def test_admin_endpoint_rejects_admin_without_bot_panel_permission(
    db: DB, client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    """有合法 admin 会话、但**没有** ``admin.bot_panel`` → 403（评审阻断项 R3）。

    这条是 R3 的核心断言：票据换的是 Bot 面板会话（插件/宿主编排的控制面），
    所以「是社区 admin」不足以放行——授权来自 ``role_permissions`` 的独立能力点。
    """
    _set_admin_cookie(
        client, await _mk_admin(auth_db, "bot_member_admin", role="member")
    )

    resp = await client.post(_ADMIN_PATH)
    assert resp.status_code == 403
    assert "admin.bot_panel" in resp.json()["message"]
