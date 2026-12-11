import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.blog import git_svc
from app.modules.blog import tasks as reconcile_blog_repos
from app.modules.blog.locks import repo_lock
from app.modules.blog.models import BlogRepoQuarantine, BlogSeries
from tests.conftest import auth_user_uid


@pytest.fixture
def repo_dir(monkeypatch, tmp_path):
    from app.config import settings

    p = str(tmp_path / "blog_repos")
    monkeypatch.setattr(settings, "blog_repo_dir", p)
    os.makedirs(p, exist_ok=True)
    return p


async def _no_redis(*_a, **_k):
    """fake get_redis：返回 None，跳过 Redis 锁（与生产同为 awaitable 契约）。"""
    return None


async def _owner_user(auth_db: AsyncSession) -> uuid.UUID:
    """blog_series.owner_id 拆库后为引用 auth realm 用户的裸 uuid(business 无 users,不再造
    User/Profile)。在 auth_db(auth_user_uid)建 owner 取其 id,满足系列归属的主键语义。"""
    return (
        await auth_user_uid(auth_db, username="owner", email="owner@example.com")
    ).id


async def _factory(db):
    """fake session factory：返回注入的内存会话（与生产 new_session 同为 async 契约）。"""
    return db


@pytest.fixture
def inject_session(monkeypatch, db):
    """让任务用 conftest 的内存会话，并跳过 Redis 锁。"""
    monkeypatch.setattr(reconcile_blog_repos, "_session_factory", lambda: _factory(db))
    monkeypatch.setattr(reconcile_blog_repos, "get_redis", _no_redis)


def _mk_repo(repo_dir, name):
    git_svc.init_bare_repo(name)


async def test_quarantine_new_orphan(db, repo_dir, inject_session):
    _mk_repo(repo_dir, "orphan1")  # 无 blog_series 记录

    await reconcile_blog_repos.reconcile_blog_repos()

    rows = (await db.execute(select(BlogRepoQuarantine))).scalars().all()
    assert len(rows) == 1
    assert rows[0].repo_name == "orphan1"
    assert os.path.isdir(f"{repo_dir}/orphan1.git")  # noqa: ASYNC240 目录不动


async def test_delete_quarantined_after_grace(db, repo_dir, inject_session):
    _mk_repo(repo_dir, "orphan2")
    # 预置一条超龄隔离
    db.add(
        BlogRepoQuarantine(
            repo_name="orphan2",
            src_dir=f"{repo_dir}/orphan2.git",
            quarantined_at=datetime.now(UTC) - timedelta(days=14),
        )
    )
    await db.flush()

    await reconcile_blog_repos.reconcile_blog_repos()

    # 已物理删除
    assert not os.path.exists(f"{repo_dir}/orphan2.git")  # noqa: ASYNC240
    rows = (await db.execute(select(BlogRepoQuarantine))).scalars().all()
    assert rows == []


async def test_skip_when_series_exists(db, auth_db, repo_dir, inject_session):
    _mk_repo(repo_dir, "live")
    owner_id = await _owner_user(auth_db)
    db.add(BlogSeries(owner_id=owner_id, title="t", repo_name="live"))
    await db.flush()

    await reconcile_blog_repos.reconcile_blog_repos()

    assert (await db.execute(select(BlogRepoQuarantine))).scalars().all() == []
    assert os.path.isdir(f"{repo_dir}/live.git")  # noqa: ASYNC240


def _expired(repo_dir, name):
    return BlogRepoQuarantine(
        repo_name=name,
        src_dir=f"{repo_dir}/{name}.git",
        quarantined_at=datetime.now(UTC) - timedelta(days=14),
    )


async def test_busy_repo_does_not_block_other_orphans(db, repo_dir, inject_session):
    for name in ("busy", "free"):
        _mk_repo(repo_dir, name)
        db.add(_expired(repo_dir, name))
    await db.flush()

    async with repo_lock("busy"):
        await reconcile_blog_repos.reconcile_blog_repos()

    remaining = await db.scalars(select(BlogRepoQuarantine.repo_name))
    assert remaining.all() == ["busy"]
    assert os.path.isdir(f"{repo_dir}/busy.git")  # noqa: ASYNC240
    assert not os.path.exists(f"{repo_dir}/free.git")  # noqa: ASYNC240


async def test_reconcile_never_deletes_a_different_path(db, repo_dir, inject_session):
    _mk_repo(repo_dir, "old")
    _mk_repo(repo_dir, "other")
    entry = _expired(repo_dir, "old")
    entry.src_dir = f"{repo_dir}/other.git"
    db.add(entry)
    await db.flush()

    await reconcile_blog_repos.reconcile_blog_repos()

    assert os.path.isdir(f"{repo_dir}/other.git")  # noqa: ASYNC240
    assert os.path.isdir(f"{repo_dir}/old.git")  # noqa: ASYNC240
    assert await db.scalar(
        select(BlogRepoQuarantine.id).where(BlogRepoQuarantine.repo_name == "old")
    ) is not None


async def test_reconcile_rechecks_owner_after_scan(db, repo_dir):
    _mk_repo(repo_dir, "restored")
    entry = _expired(repo_dir, "restored")
    db.add(entry)
    await db.flush()
    db.add(BlogSeries(owner_id=uuid.uuid4(), title="Restored", repo_name="restored"))
    await db.flush()

    await reconcile_blog_repos._purge_expired(
        db, entry, entry.src_dir, datetime.now(UTC) - timedelta(days=7)
    )
    await db.flush()

    assert os.path.isdir(f"{repo_dir}/restored.git")  # noqa: ASYNC240
    assert await db.scalar(select(BlogRepoQuarantine.id)) is None


async def test_replacing_quarantine_resets_grace_period(db, repo_dir):
    _mk_repo(repo_dir, "reused")
    stale = _expired(repo_dir, "reused")
    db.add(stale)
    await db.flush()
    await db.delete(stale)
    await db.flush()
    fresh = BlogRepoQuarantine(
        repo_name="reused", src_dir=stale.src_dir, quarantined_at=datetime.now(UTC)
    )
    db.add(fresh)
    await db.flush()

    await reconcile_blog_repos._purge_expired(
        db, stale, stale.src_dir, datetime.now(UTC) - timedelta(days=7)
    )
    await db.flush()

    assert os.path.isdir(f"{repo_dir}/reused.git")  # noqa: ASYNC240
    assert await db.scalar(select(BlogRepoQuarantine.id)) == fresh.id
