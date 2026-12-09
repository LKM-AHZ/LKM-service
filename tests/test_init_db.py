"""模块5：init_db 多 worker 迁移锁（Redis 串行化；不可用 fail-open）。"""

import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from auth.db import init as auth_init_mod

import app.redis as redis_mod
from app.config import settings
from app.db import init_db as init_db_mod


@pytest.fixture(autouse=True)
async def reset_redis_globals() -> AsyncIterator[None]:
    redis_mod._client = None
    redis_mod._client_pool = None
    yield
    await redis_mod.close_redis()
    redis_mod._client = None
    redis_mod._client_pool = None


@pytest.fixture(autouse=True)
async def _mock_seed(monkeypatch: Any) -> AsyncIterator[None]:
    """隔离 RBAC seed 的 DB 副作用：锁测试只验证迁移锁行为。

    init_db 现在会调 _seed_base_data（种默认权限），它内部 new_session() 连的是
    真实配置库，会污染开发库并拖慢锁测试；故这里 mock 为 no-op，seed 正确性由
    test_rbac_seed.py 与 test_invokes_rbac_seed（恢复真实实现）覆盖。
    """
    if not hasattr(init_db_mod, "_REAL_seed_base_data"):
        init_db_mod._REAL_seed_base_data = init_db_mod._seed_base_data

    async def _noop() -> None:
        return None

    monkeypatch.setattr(init_db_mod, "_seed_base_data", _noop)
    yield


async def _enable_fake_redis(monkeypatch: Any) -> Any:
    import fakeredis.aioredis

    fake = fakeredis.aioredis.FakeRedis()

    def _from_url(cls: Any, url: str, **kwargs: Any) -> Any:
        return fake

    monkeypatch.setattr(redis_mod.Redis, "from_url", classmethod(_from_url))
    monkeypatch.setattr(settings, "redis_url", "redis://localhost:6379/0")
    # auth 迁移锁走 auth.redis（拆仓后独立模块单例），同一 fake 也要接上。
    import auth.redis as auth_redis
    from auth.config import settings as auth_settings

    monkeypatch.setattr(auth_redis.Redis, "from_url", classmethod(_from_url))
    monkeypatch.setattr(auth_settings, "redis_url", "redis://localhost:6379/0")
    return fake


async def test_lock_acquired_when_redis_available(monkeypatch) -> None:
    """Redis 可用且无竞争者 → 抢到锁，init_db 正常跑迁移并释放。"""
    fake = await _enable_fake_redis(monkeypatch)
    monkeypatch.setattr(settings, "use_alembic", True)
    ran = 0

    def _fake_ide() -> None:
        nonlocal ran
        ran += 1

    monkeypatch.setattr(init_db_mod, "_run_upgrade", _fake_ide)
    await init_db_mod.init_db()
    assert ran == 1
    # 迁移结束锁已释放（键不存在或已被删）
    held = await fake.get(init_db_mod._MIGRATION_LOCK_KEY)
    assert held is None


async def test_lock_serializes_waiting_worker(monkeypatch) -> None:
    """已有 worker 持锁 → 当前 worker 等待；锁释放后重新抢占再迁移。"""
    fake = await _enable_fake_redis(monkeypatch)
    monkeypatch.setattr(settings, "use_alembic", True)
    # 预置一把锁，模拟另一个 worker 正在迁移
    await fake.set(init_db_mod._MIGRATION_LOCK_KEY, "1", nx=True)
    ran = 0

    def _fake_ide() -> None:
        nonlocal ran
        ran += 1

    monkeypatch.setattr(init_db_mod, "_run_upgrade", _fake_ide)
    # 持锁方中途释放，使等待者能抢占
    original_sleep = init_db_mod.asyncio.sleep

    async def _release_after_sleep(_d: float) -> None:
        await original_sleep(0)
        await fake.delete(init_db_mod._MIGRATION_LOCK_KEY)

    monkeypatch.setattr(init_db_mod.asyncio, "sleep", _release_after_sleep)
    await init_db_mod.init_db()
    assert ran == 1


async def test_invokes_rbac_seed(monkeypatch) -> None:
    """schema 就绪后 init_db 恒调用 RBAC seed（种子权限映射，取代人工 CLI）。"""
    # 恢复 autouse _mock_seed 替换掉的真实实现，验证 seed 真实落库
    monkeypatch.setattr(
        init_db_mod, "_seed_base_data", init_db_mod._REAL_seed_base_data
    )
    from sqlalchemy import func, select, text
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )
    from sqlalchemy.pool import StaticPool

    import app.db.session as db_session
    from app.db.base import Base
    from app.modules.admin.models import RolePermission
    from app.modules.rbac.permissions import DEFAULT_GRANTS

    # 建一个隔离 PG schema（业务库），StaticPool 单连接 + SET search_path → 该连接所有
    # 会话（含 seed 落库）都落此 schema，避免误写开发库；测毕 drop。模式与 conftest 一致。
    schema = f"s_rbac_seed_{os.getpid()}"
    engine = create_async_engine(settings.database_url, poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        await conn.execute(text(f'SET search_path TO "{schema}"'))
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(
        autocommit=False, autoflush=False, bind=engine, expire_on_commit=False
    )
    session: AsyncSession = SessionLocal()

    async def _fake_new_session() -> AsyncSession:
        # 同一引擎（StaticPool 已 SET search_path）→ 新会话仍落在该 schema
        return SessionLocal()

    # 后台路径（seed/建表）现走 worker 独立池的 new_worker_session；init_db 内部是
    # **函数内** import，运行时从 core.db.session 取属性，故 patch 该名字即可生效。
    monkeypatch.setattr(db_session, "new_worker_session", _fake_new_session)

    async def _noop_create_all() -> None:
        return None

    monkeypatch.setattr(init_db_mod, "_create_all", _noop_create_all)
    # use_alembic 默认 False → 走 create_all 分支 + seed
    await init_db_mod.init_db()

    await session.execute(text(f'SET search_path TO "{schema}"'))
    total = (
        await session.execute(select(func.count()).select_from(RolePermission))
    ).scalar_one()
    expected = sum(len(v) for v in DEFAULT_GRANTS.values())
    assert total == expected
    await session.close()
    await engine.dispose()

    # drop 该一次性 schema
    _clean = create_async_engine(settings.database_url)
    async with _clean.begin() as conn:
        await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
    await _clean.dispose()


async def test_fail_open_when_redis_disabled(monkeypatch) -> None:
    """Redis 未配置 → 不设锁直接跑（dev 单 worker 场景）。"""
    monkeypatch.setattr(settings, "redis_url", "")
    monkeypatch.setattr(settings, "use_alembic", True)
    ran = 0

    def _fake_ide() -> None:
        nonlocal ran
        ran += 1

    monkeypatch.setattr(init_db_mod, "_run_upgrade", _fake_ide)
    await init_db_mod.init_db()
    assert ran == 1


# ─────────────────────────────────────────────────────────────────────────────
# AUTH 独立库 schema 初始化（M3.B 拆库后 auth 进程自持；见 init_auth_db）
# ─────────────────────────────────────────────────────────────────────────────


async def test_init_auth_db_create_all_channel(monkeypatch) -> None:
    """use_alembic=False → 走 AuthBase.create_all 通道，不触第二迁移链。"""
    from auth.config import settings as auth_settings

    monkeypatch.setattr(auth_settings, "use_alembic", False)
    calls: list[str] = []

    async def _fake_create() -> None:
        calls.append("create_all")

    def _fake_upgrade() -> None:
        calls.append("upgrade")

    monkeypatch.setattr(auth_init_mod, "_create_auth_all", _fake_create)
    monkeypatch.setattr(auth_init_mod, "_run_auth_upgrade", _fake_upgrade)
    await auth_init_mod.init_auth_db()
    assert calls == ["create_all"]


async def test_init_auth_db_alembic_channel_uses_auth_lock(monkeypatch) -> None:
    """use_alembic=True → 走 auth 第二迁移链，且用独立的 auth 迁移锁。"""
    fake = await _enable_fake_redis(monkeypatch)
    from auth.config import settings as auth_settings

    monkeypatch.setattr(auth_settings, "use_alembic", True)
    calls: list[str] = []

    async def _fake_create() -> None:
        calls.append("create_all")

    def _fake_upgrade() -> None:
        calls.append("upgrade")

    monkeypatch.setattr(auth_init_mod, "_create_auth_all", _fake_create)
    monkeypatch.setattr(auth_init_mod, "_run_auth_upgrade", _fake_upgrade)
    await auth_init_mod.init_auth_db()
    assert calls == ["upgrade"]
    # 锁已释放；且业务链 key 未被本通道占用/误删
    assert await fake.get(auth_init_mod._AUTH_MIGRATION_LOCK_KEY) is None


async def test_create_auth_all_builds_all_auth_tables(monkeypatch) -> None:
    """通道落库：AuthBase.create_all 在 auth 库建出全部 18 张 auth 表。"""
    import auth.db.session as auth_session_mod
    from auth.db.base import auth_metadata
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import StaticPool

    schema = f"s_auth_init_{os.getpid()}"
    engine = create_async_engine(settings.auth_database_url, poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        await conn.execute(text(f'SET search_path TO "{schema}"'))

    # _create_auth_all 内部 import get_auth_engine → patch 模块属性即生效
    monkeypatch.setattr(auth_session_mod, "get_auth_engine", lambda: engine)
    try:
        await auth_init_mod._create_auth_all()
        async with engine.connect() as conn:
            n = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM information_schema.tables "
                        "WHERE table_schema = :s AND table_type = 'BASE TABLE'"
                    ),
                    {"s": schema},
                )
            ).scalar_one()
        assert n == len(auth_metadata.tables)
    finally:
        await engine.dispose()
        clean = create_async_engine(settings.auth_database_url)
        async with clean.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await clean.dispose()


async def test_create_auth_all_repairs_existing_profile(auth_db, monkeypatch) -> None:
    """默认启动路径也应补旧表字段并修复脚本创建的 admin:admin。"""
    import auth.db.session as auth_session_mod
    from auth.models import Profile, User
    from sqlalchemy import text

    user = User(
        username="legacy_create_all_admin",
        hashed_password="unused",
        account_level="admin",
    )
    auth_db.add(user)
    await auth_db.flush()
    auth_db.add(Profile(user_id=user.id, role="admin"))
    await auth_db.commit()
    await auth_db.execute(text("ALTER TABLE profiles DROP COLUMN contact_links"))
    await auth_db.commit()

    monkeypatch.setattr(auth_session_mod, "get_auth_engine", lambda: auth_db.bind)
    await auth_init_mod._create_auth_all()
    row = (
        await auth_db.execute(
            text("SELECT role, contact_links FROM profiles WHERE user_id = :user_id"),
            {"user_id": user.id},
        )
    ).one()
    assert row.role == "super_admin"
    assert row.contact_links == []


async def test_auth_metadata_disjoint_from_business_base() -> None:
    """拆库不变量：auth 表（users/profiles…）只挂 AuthBase，不进业务 Base.metadata。"""
    from auth.db.base import auth_metadata

    from app.db.base import Base
    from app.db.model_registry import ensure_all_models

    ensure_all_models()
    assert set(auth_metadata.tables).isdisjoint(Base.metadata.tables)
    assert "users" in auth_metadata.tables
    assert "users" not in Base.metadata.tables


def _assert_alembic_chain(
    ini_name: str, baseline: str, repo_root: Path | None = None
) -> None:
    """迁移链结构不变量：单头、以指定基线为根、父 revision 都存在。

    不把当前 head 写死：基线的历史增量已折入，之后的新改动按增量追加，每次新增
    revision 都改断言只会制造噪音；链完整性由 ``scripts/check_migrations.py`` 深检。
    """
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    repo_root = repo_root or Path(__file__).resolve().parents[1]
    script = ScriptDirectory.from_config(Config(str(repo_root / ini_name)))
    revisions = list(script.walk_revisions())

    assert len(script.get_heads()) == 1, "迁移链应只有一个 head（无分叉）"
    assert [r.revision for r in revisions if r.down_revision is None] == [baseline]

    known = {r.revision for r in revisions}
    for rev in revisions:
        down = rev.down_revision
        parents = (down,) if isinstance(down, str) else tuple(down or ())
        assert all(p in known for p in parents), f"{rev.revision} 的父 revision 不存在"


def test_auth_alembic_chain_head() -> None:
    """auth 迁移链：单头，自包含基线为根，增量 revision 线性衔接。"""
    # auth 链随 LKM-auth 仓；以已导入模块反查仓根，不写死检出布局。
    auth_root = Path(auth_init_mod.__file__).resolve().parents[2]
    _assert_alembic_chain("alembic.auth.ini", "0001_auth_baseline", auth_root)


def test_business_alembic_chain_head() -> None:
    """业务链：单头，自包含基线为根，增量 revision 线性衔接。"""
    _assert_alembic_chain("alembic.ini", "0001_initial")


async def test_additive_schema_sync_adds_missing_columns_and_indexes() -> None:
    """create_all 通道的加性同步：已存在的表缺列/缺索引时被补上，且幂等。

    覆盖真实升级缺口——既有部署（表由 create_all 建）新增列后若不补，新代码查询该列
    即 UndefinedColumn；而 create_all 对已存在的表是 no-op。
    """
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import StaticPool

    from app.db.base import Base
    from app.db.init_db import _sync_additive_schema
    from app.db.model_registry import ensure_all_models

    ensure_all_models()
    schema = f"s_additive_{os.getpid()}"
    engine = create_async_engine(settings.database_url, poolclass=StaticPool)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text(f'SET search_path TO "{schema}"'))
            # 造「升级前」形态：全量建表后删掉本批新增的两列（真实场景就是加列）
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(
                text(
                    "ALTER TABLE content_items "
                    "DROP COLUMN search_vector, DROP COLUMN counts_reconciled_at"
                )
            )
            changed = await conn.run_sync(_sync_additive_schema)
            assert any(c.endswith("content_items.search_vector") for c in changed)
            assert any(
                c.endswith("content_items.counts_reconciled_at") for c in changed
            )

            cols = (
                await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = :s AND table_name = 'content_items'"
                    ),
                    {"s": schema},
                )
            ).scalars()
            names = set(cols)
            assert {"search_vector", "counts_reconciled_at"} <= names

            # 幂等：二次同步不再有任何改动
            assert await conn.run_sync(_sync_additive_schema) == []
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    finally:
        await engine.dispose()


async def test_additive_schema_sync_skips_not_null_without_default() -> None:
    """NOT NULL 且无 server_default 的缺列**跳过**（避免 ADD COLUMN 失败把启动搞挂）。"""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import StaticPool

    from app.db.base import Base
    from app.db.init_db import _sync_additive_schema
    from app.db.model_registry import ensure_all_models

    ensure_all_models()
    schema = f"s_additive2_{os.getpid()}"
    engine = create_async_engine(settings.database_url, poolclass=StaticPool)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text(f'SET search_path TO "{schema}"'))
            await conn.run_sync(Base.metadata.create_all)
            # title 是 NOT NULL 且模型无 server_default → 补列必然失败，故应被跳过
            await conn.execute(
                text("ALTER TABLE content_items DROP COLUMN title CASCADE")
            )
            changed = await conn.run_sync(_sync_additive_schema)
            assert not any(c.endswith(".title") for c in changed)
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    finally:
        await engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# 批 2：TimescaleDB 装配（hypertable）
# ─────────────────────────────────────────────────────────────────────────────


def test_hypertable_unique_indexes_include_partition_column() -> None:
    """hypertable 硬约束的回归锚（批 2）。

    ``create_hypertable`` 要求表上**每个唯一索引都包含分区列**（这里是 ``created_at``）：
    主键与各表的幂等约束都必须带上它。一旦有人把 PK 改回单列 ``id``，装配会静默降级成
    普通表（扩展可用也转不了），分区/压缩/cagg 就此悄悄失效——这个断言让它在单测阶段就红。

    以 ``_HYPERTABLE_SPECS`` 为**单一事实源**遍历（清单与断言同源，新增 hypertable 表自动
    纳入，不会漏）。
    """
    import sqlalchemy as sa

    from app.db.base import Base
    from app.db.init_db import _HYPERTABLE_SPECS
    from app.db.model_registry import ensure_all_models

    ensure_all_models()
    assert _HYPERTABLE_SPECS, "hypertable 清单为空"
    for table_name, partition_col, _interval in _HYPERTABLE_SPECS:
        table = Base.metadata.tables[table_name]
        unique_keys = [tuple(c.name for c in table.primary_key.columns)]
        unique_keys += [
            tuple(sorted(c.name for c in con.columns))
            for con in table.constraints
            if isinstance(con, sa.UniqueConstraint)
        ]
        assert unique_keys, f"{table_name} 无唯一索引"
        for cols in unique_keys:
            assert partition_col in cols, (
                f"{table_name} 的唯一索引缺分区列 {partition_col}：{cols}"
            )


async def test_timescale_assembly_is_optional_and_non_fatal() -> None:
    """TimescaleDB 装配是**可选增强**：扩展不可用时只告警并整体跳过，不抛异常。

    覆盖真实环境差异——CI/本机的 ``postgres:16-alpine`` 与手工安装的主机 PG 都没有
    ``timescaledb``：此时 ``_create_all`` 必须照常建表并启动，两表退化为普通表
    （主键多一列 ``created_at`` 无副作用）。有 ``timescaledb`` 的库上则走真实装配路径。
    """
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import StaticPool

    from app.db.base import Base
    from app.db.init_db import _ensure_hypertables, _ensure_timescaledb
    from app.db.model_registry import ensure_all_models

    ensure_all_models()
    schema = f"s_timescale_{os.getpid()}"
    engine = create_async_engine(settings.database_url, poolclass=StaticPool)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text(f'SET search_path TO "{schema}"'))
            await conn.run_sync(Base.metadata.create_all)

            available = await _ensure_timescaledb(conn)
            assert isinstance(available, bool)
            # 无论扩展是否可用，装配都不得抛错：不可用时返回空列表（逐条降级跳过）
            changed = await _ensure_hypertables(conn)
            assert isinstance(changed, list)
            if not available:
                assert changed == []

            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    finally:
        await engine.dispose()


def test_outbox_scan_does_not_drop_old_pending_events() -> None:
    """长时间停机后的待投递事件仍可被 relay 认领。"""
    from datetime import UTC, datetime

    from app.outbox_relay import _claimable

    assert all(
        "created_at" not in str(condition)
        for condition in _claimable(datetime.now(UTC))
    )


async def test_timescale_setup_removes_unsafe_outbox_retention() -> None:
    from unittest.mock import AsyncMock

    from app.db.init_db import _ensure_hypertables

    conn = AsyncMock()
    await _ensure_hypertables(conn)
    statements = [str(call.args[0]) for call in conn.execute.call_args_list]
    assert any("remove_retention_policy('outbox_events'" in sql for sql in statements)
    assert not any("add_retention_policy" in sql for sql in statements)
