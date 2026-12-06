"""AUTH 独立库 schema 初始化（「进程=库边界」：由 auth 进程自持）。

原位于 ``app/db/init_db.py``，随 auth 拆包迁入：auth 库的 create_all 降级通道与
``alembic_auth`` 第二迁移链只服务 auth 进程，归 auth 包持有；业务库链仍由
``core.db.init_db`` 负责，两者互不触达。

通道与业务库一致：

- ``settings.use_alembic=False``（默认/生产 compose）→ ``auth_metadata.create_all``；
- ``True``（历史库/显式迁移）→ 驱动 ``alembic_auth/``（锁 key 与业务链分离，
  见 ``core.db.migration_lock``，避免业务/auth 迁移互相阻塞）。

由 auth 进程调用而非单体：单体不实例化 auth 引擎（见 ``auth.db.session`` 装配规则）。
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from core.config import settings
from core.db.migration_lock import acquire_migration_lock, release_migration_lock
from core.db.shared_objects import ensure_shared_objects

logger = logging.getLogger("lkm.init_db")

_AUTH_MIGRATION_LOCK_KEY = "lkm:migration:auth:lock"


def _run_auth_upgrade() -> None:
    """在独立线程里同步执行 auth 独立库的 Alembic upgrade head。

    与 ``core.db.init_db._run_upgrade`` 同因（env.py 在线迁移自带 ``asyncio.run``，须躲开
    lifespan 已运行的事件循环）：驱动 ``alembic.auth.ini`` → ``alembic_auth/``，
    其 env.py 的 URL 取自 ``settings.auth_database_url``（async→sync 方言）。
    """
    from alembic.config import Config

    from alembic import command

    repo_root = Path(__file__).resolve().parent.parent.parent
    cfg = Config(str(repo_root / "alembic.auth.ini"))
    command.upgrade(cfg, "head")


async def _create_auth_all() -> None:
    """auth 独立库 create_all 降级通道（``settings.use_alembic=False``）。

    只建 ``auth_metadata``（AuthBase）缺失的表，幂等；先 ``register_models()`` 把
    auth 各 models.py 注册进 metadata。连的是 auth 专属引擎（``auth.db.session``），
    **不碰业务库**。
    """
    from auth import register_models
    from auth.db.base import auth_metadata
    from auth.db.session import get_auth_engine

    register_models()
    engine = get_auth_engine()
    async with engine.begin() as conn:
        # DDL 解除语句超时（同 core.db.init_db._create_all）：auth 库的补列/建索引
        # 在应用连接的 `statement_timeout`（默认 30s）下可能被误杀。
        await conn.execute(sa.text("SET LOCAL statement_timeout = 0"))
        await ensure_shared_objects(conn)
        await conn.run_sync(auth_metadata.create_all)
        # create_all 不会修改已有 profiles 表；默认 Compose 也需补列并修复旧建号角色。
        await conn.execute(
            sa.text(
                "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS "
                "contact_links JSON NOT NULL DEFAULT '[]'::json"
            )
        )
        for _ddl in (
            "ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS "
            "client_id VARCHAR(64)",
            "ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS scopes JSON",
            "ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS "
            "sudo_until TIMESTAMPTZ",
            "ALTER TABLE auth_challenges ADD COLUMN IF NOT EXISTS "
            "session_hash VARCHAR(64)",
            # 桌面「设备与会话」页的后加列（create_all 不改既有表）
            "ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS "
            "device_id VARCHAR(128)",
            "ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS "
            "device_name VARCHAR(200)",
            "ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS "
            "label VARCHAR(200)",
            "ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS "
            "platform INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS "
            "ip_address VARCHAR(45)",
            "ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS "
            "user_agent VARCHAR(500)",
            "ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS location JSON",
            "ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS "
            "trusted BOOLEAN NOT NULL DEFAULT FALSE",
            "ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS parent_id UUID",
            "ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS "
            "last_used_at TIMESTAMPTZ",
            "CREATE INDEX IF NOT EXISTS ix_refresh_tokens_parent_id "
            "ON refresh_tokens (parent_id)",
            "ALTER TABLE oauth_auth_codes ADD COLUMN IF NOT EXISTS "
            "parent_session_id UUID",
            "ALTER TABLE oauth_clients ADD COLUMN IF NOT EXISTS "
            "picture_id UUID",
            "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS active_badge JSON",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS activated_at TIMESTAMPTZ",
        ):
            await conn.execute(sa.text(_ddl))
        await conn.execute(
            sa.text(
                """
                UPDATE profiles AS p
                SET role = 'super_admin'
                FROM users AS u
                WHERE p.user_id = u.id
                  AND u.account_level = 'admin'
                  AND p.role = 'admin'
                """
            )
        )
        await _ensure_audit_hypertable(conn)


async def _ensure_audit_hypertable(conn: Any) -> None:
    """新库自动装配审计 hypertable；旧单列主键由 Alembic 迁移处理。"""
    import sqlalchemy as sa
    from sqlalchemy.exc import DBAPIError

    # TimescaleDB 不存在或旧表主键尚未迁移时，保留普通 PG 表的读写能力。
    for sql in (
        "CREATE EXTENSION IF NOT EXISTS timescaledb",
        "SELECT create_hypertable('audit_logs', 'created_at', "
        "chunk_time_interval => INTERVAL '7 days', "
        "if_not_exists => TRUE, migrate_data => TRUE)",
    ):
        sp = await conn.begin_nested()
        try:
            await conn.execute(sa.text(sql))
            await sp.commit()
        except DBAPIError as exc:
            await sp.rollback()
            logger.warning("auth audit_logs TimescaleDB 装配跳过：%s", exc)
            return


# —— schema 初始化完成标志（进程内状态，供 auth readiness 如实上报）——
# 与单体 core.db.init_db 的标志同因：启动不阻塞后，进程可能在 auth 库 schema 尚未就绪时
# 应答探针；只看 `SELECT 1` 会误报 up（DB 可达但 users 表还没建）。
_auth_db_initialized: bool = False


def is_auth_db_initialized() -> bool:
    """本进程的 auth 库 schema 是否已初始化成功（失败或仍在进行中均为 False）。"""
    return _auth_db_initialized


async def init_auth_db() -> None:
    """把 **auth 独立库** schema 初始化到最新（auth 进程启动时调用）。

    业务库 schema 由 backend 进程负责，auth 库由 auth 进程自持（「进程=库边界」）。
    成败记入 ``_auth_db_initialized``，供 readiness 如实上报（见 ``auth.health.probe_db``）。
    """
    global _auth_db_initialized
    try:
        await _init_auth_db_schema()
    except Exception:
        _auth_db_initialized = False
        raise
    _auth_db_initialized = True


async def _init_auth_db_schema() -> None:
    """:func:`init_auth_db` 的实际建表/迁移体；成败由 init_auth_db 记录进标志。"""
    if not settings.use_alembic:
        await _create_auth_all()
        logger.info("auth schema initialized via create_all (AuthBase)")
        return
    held = await acquire_migration_lock(_AUTH_MIGRATION_LOCK_KEY)
    try:
        await asyncio.to_thread(_run_auth_upgrade)
        logger.info("auth schema upgraded via alembic_auth")
    finally:
        await release_migration_lock(held, _AUTH_MIGRATION_LOCK_KEY)
