"""配置单一来源（蓝图 §6.5.1「不散落 os.getenv；所有配置可 --help 自检」）。

本测试是**防回潮门禁**：任何新增的 ``os.getenv`` 都必须先收到 ``core/config.Settings``，否则
它会绕过 Settings 的校验/文档/默认值分层，成为第二个真相源（本轮就抓到
``LKM_CLICKHOUSE_EXPORT_WINDOW`` 被 flows 又读了一遍）。

允许的例外（逐条给出理由，且**按文件**而非按名字白名单，缩小漂移面）：
- ``core/config.py``：``is_test_env`` 读 pytest 注入的 ``PYTEST_RUNNING``——它是测试运行
  探针而非应用配置；``LKM_ENV`` 已走 ``settings.env``。
- ``core/secrets_bootstrap.py``：它的**职责**就是把 Infisical 拉到的东西写进 ``os.environ``
  （在 Settings 之前跑的引导层），不读即无法工作。
- ``auth/tasks.py``：给 Prefect 客户端**写** ``PREFECT_API_*``（库契约要求，见该处注释）。
- ``scripts/check_schema_drift.py`` / ``scripts/check_migrations.py``：给 alembic 子进程
  备环境（临时库名、core/auth 的 PYTHONPATH），不是运行期配置。
- ``app/modules/files/seed.py``：开发用 seed CLI 的 ``SEED_DEMO_FILES=1`` 运行闸门
  （仅 ``__main__`` 入口，防止把只有元数据的演示行写进真实库），不是运行期配置。
"""

from __future__ import annotations

import re
from pathlib import Path

import auth as _auth_pkg
import pytest

# core/auth 拆到独立仓 LKM-auth（路径由已导入包反查，不写死检出布局）。
_AUTH_ROOT = Path(_auth_pkg.__file__).resolve().parent.parent
_PACKAGES = (
    ("app", None),
    ("boot", None),
    ("scripts", None),
    ("loadtest", None),
    ("auth", _AUTH_ROOT),
    ("core", _AUTH_ROOT),
)
#: 允许出现 ``os.environ`` 的文件（理由见模块 docstring）。
_ALLOWED_ENVIRON_FILES = {
    # 拆仓后两侧各自持有 Settings / 引导层（同一职责，分别落在两个包）。
    "app/config.py",
    "auth/config.py",
    "app/secrets_bootstrap.py",
    "auth/secrets_bootstrap.py",
    "auth/tasks.py",
    # 运维校验脚本：把临时库名注入 alembic 子进程（读-改-写 os.environ 副本），
    # 不是运行期配置，不进 Settings。
    "scripts/check_schema_drift.py",
    # 迁移体检：给 alembic 子进程注入 PYTHONPATH（core/auth 在 LKM-auth 仓），
    # 同样是子进程环境而非运行期配置。
    "scripts/check_migrations.py",
    # 开发用 seed CLI 的运行闸门（SEED_DEMO_FILES=1），只在 __main__ 入口读取。
    "app/modules/files/seed.py",
}

_GETENV = re.compile(r"\bos\.getenv\s*\(")
_ENVIRON = re.compile(r"\bos\.environ\b")


def _py_files() -> list[tuple[str, Path]]:
    """返回 ``(相对路径, 文件)``；core/auth 相对 LKM-auth 仓根，其余相对本仓根。"""
    root = Path(__file__).resolve().parent.parent
    files: list[tuple[str, Path]] = []
    for pkg, base in _PACKAGES:
        base = root if base is None else base
        files.extend(
            (path.relative_to(base).as_posix(), path)
            for path in sorted((base / pkg).rglob("*.py"))
        )
    return files


def test_no_os_getenv_outside_settings() -> None:
    offenders = [
        f"{rel}:{i}"
        for rel, p in _py_files()
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if _GETENV.search(line) and not line.lstrip().startswith("#")
    ]
    assert offenders == [], (
        "禁止 os.getenv：配置必须收口到 core/config.Settings（§6.5.1）。"
        f"新增项请加 Settings 字段；确有例外请连同理由登记进本测试的允许清单。命中：{offenders}"
    )


def test_os_environ_only_in_allowlisted_files() -> None:
    offenders = [
        f"{rel}:{i}"
        for rel, p in _py_files()
        if rel not in _ALLOWED_ENVIRON_FILES
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if _ENVIRON.search(line) and not line.lstrip().startswith("#")
    ]
    assert offenders == [], (
        "os.environ 只允许出现在本测试允许清单内的文件（理由见 docstring）。"
        f"命中：{offenders}"
    )


def test_rbac_constraints_come_from_settings(monkeypatch) -> None:
    """RBAC 职责分离策略经 Settings 收口（env 名不变），非法配置仍拒绝启动。

    门禁禁止 ``os.getenv``，故策略从 ``settings.rbac_{ssd,dsd}_constraints`` 取；本用例证明
    ``LKM_RBAC_SSD_CONSTRAINTS`` → 字段 → 解析这条链是通的，且畸形输入仍抛 ValueError。
    """
    from app import rbac_roles
    from app.config import Settings

    monkeypatch.setenv(
        "LKM_RBAC_SSD_CONSTRAINTS",
        '[{"roles":["admin:content_reviewer","admin:content_publisher"],"max_roles":1}]',
    )
    fresh = Settings()
    assert rbac_roles._load_constraints(
        "LKM_RBAC_SSD_CONSTRAINTS", fresh.rbac_ssd_constraints
    ) == (
        rbac_roles.SeparationConstraint(
            frozenset({"admin:content_reviewer", "admin:content_publisher"}), 1
        ),
    )
    assert fresh.rbac_dsd_constraints == "[]"  # 未设 env → 默认空策略

    for bad in ("not-json", '[{"roles":["admin:super_admin"],"max_roles":1}]'):
        with pytest.raises(ValueError):
            rbac_roles._load_constraints("LKM_RBAC_SSD_CONSTRAINTS", bad)


def test_settings_expose_the_collected_fields() -> None:
    """本轮收口的字段确实在 Settings 上（env 名由 ``env_prefix=LKM_`` 自动派生）。"""
    from app.config import is_test_env, settings

    assert settings.prefect_work_pool == "lkm"
    assert settings.prefect_source == "/app"
    assert settings.prefect_flow_deployment_name == "reconcile"
    assert settings.user_dim_reconcile_max_rounds == 200
    assert settings.jwks_refresh_s == 300
    assert settings.bot_sso_audience == "lkm:bot"
    assert settings.bot_sso_type == "bot_sso"
    assert settings.bot_sso_issuer == "lkm-auth"
    assert settings.bot_sso_account_level == "admin"
    assert settings.bot_sso_ttl_seconds == 60
    assert settings.db_pool_recycle_s == 1800
    assert settings.db_pool_timeout_s == 30.0
    assert callable(is_test_env)


def test_bot_sso_env_names_map_to_settings(monkeypatch) -> None:
    """部署契约：``LKM_BOT_SSO_*`` 这组 env 名必须能落到对应 Settings 字段。

    收口到 Settings 后，env → 值在 ``Settings()`` 构造期完成（``env_prefix=LKM_``），故这里
    重新构造一份 Settings 验证名字接得上——env 名与 compose/k8s/LKM-bot 消费侧一字不差。
    """
    from app.config import Settings

    overrides = {
        "LKM_BOT_SSO_AUDIENCE": "lkm:bot-x",
        "LKM_BOT_SSO_TYPE": "bot_sso_x",
        "LKM_BOT_SSO_ISSUER": "auth-x",
        "LKM_BOT_SSO_ACCOUNT_LEVEL": "superadmin",
        "LKM_BOT_SSO_TTL_SECONDS": "30",
        "LKM_PREFECT_WORK_POOL": "pool-x",
        "LKM_PREFECT_SOURCE": "/srv",
        "LKM_PREFECT_FLOW_DEPLOYMENT_NAME": "reconcile-x",
        "LKM_USER_DIM_RECONCILE_MAX_ROUNDS": "7",
        "LKM_JWKS_REFRESH_S": "60",
        "LKM_DB_POOL_RECYCLE_S": "600",
    }
    for name, value in overrides.items():
        monkeypatch.setenv(name, value)
    fresh = Settings()
    assert fresh.bot_sso_audience == "lkm:bot-x"
    assert fresh.bot_sso_type == "bot_sso_x"
    assert fresh.bot_sso_issuer == "auth-x"
    assert fresh.bot_sso_account_level == "superadmin"
    assert fresh.bot_sso_ttl_seconds == 30
    assert fresh.prefect_work_pool == "pool-x"
    assert fresh.prefect_source == "/srv"
    assert fresh.prefect_flow_deployment_name == "reconcile-x"
    assert fresh.user_dim_reconcile_max_rounds == 7
    assert fresh.jwks_refresh_s == 60
    assert fresh.db_pool_recycle_s == 600


def test_bot_sso_constants_come_from_settings() -> None:
    """``auth.bot_sso`` 的协议常量是 Settings 的别名（不是各自 ``os.environ.get``）。"""
    from auth.bot_sso import (
        BOT_SSO_ACCOUNT_LEVEL,
        BOT_SSO_AUD,
        BOT_SSO_ISSUER,
        BOT_SSO_TTL_SECONDS,
        BOT_SSO_TYPE,
    )

    from app.config import settings

    assert settings.bot_sso_audience == BOT_SSO_AUD
    assert settings.bot_sso_type == BOT_SSO_TYPE
    assert settings.bot_sso_issuer == BOT_SSO_ISSUER
    assert settings.bot_sso_account_level == BOT_SSO_ACCOUNT_LEVEL
    assert settings.bot_sso_ttl_seconds == BOT_SSO_TTL_SECONDS


def test_bot_sso_ttl_is_clamped() -> None:
    """TTL 钳制仍生效（下界兜底 + 上界 300s），否则配大了就是长期可重放的票据。"""
    from auth.bot_sso import _TTL_MAX_SECONDS, _clamp_ttl

    assert _clamp_ttl(0) == 60
    assert _clamp_ttl(-5) == 60
    assert _clamp_ttl(120) == 120
    assert _clamp_ttl(99999) == _TTL_MAX_SECONDS


def test_operator_and_loadtest_env_names_map_to_settings(monkeypatch) -> None:
    """脚本仍接受原有环境变量名；敏感字段由 SecretStr 承载。"""
    from app.config import Settings
    from app.secrets import reveal

    monkeypatch.setenv("LKM_ADMIN_PASSWORD", "operator-secret")
    monkeypatch.setenv("LKM_ADMIN_2FA_DUMP", "1")
    monkeypatch.setenv("LKM_BENCH_USER", "loadtest-user")
    monkeypatch.setenv("LKM_BENCH_PASSWORD", "loadtest-secret")
    monkeypatch.setenv("LKM_BENCH_AUTH_LOGIN_URL", "http://auth:8001/login")
    fresh = Settings()
    assert reveal(fresh.admin_password) == "operator-secret"
    assert fresh.admin_2fa_dump == "1"
    assert fresh.bench_user == "loadtest-user"
    assert reveal(fresh.bench_password) == "loadtest-secret"
    assert fresh.bench_auth_login_url == "http://auth:8001/login"
