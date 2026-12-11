"""blog 模块队列任务：孤儿博客 git 仓库周对账。

隔离/回收无 blog_series 记录的裸仓库。每周四 04:00 由 scheduler 发布 cron.reconcile
到 system/cron topic，本任务经 jobs 订阅消费执行。

任务无请求上下文，自建独立会话（模块级 ``_session_factory`` seam，测试可替换
为 conftest 的内存会话）。Redis 锁防自相竞争，删前复查 blog_series 存在性防误删。
"""

import asyncio
import logging
import os
import shutil
import uuid
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.session import new_worker_session as new_session
from app.err import BizError, CommonErr
from app.messaging import RKEY_RECONCILE, SUB_JOBS
from app.modules.blog.locks import repo_lock, run_repo_write
from app.modules.blog.models import BlogRepoQuarantine, BlogSeries
from app.redis import get_redis
from app.task_registry import register_cron_job, register_task

logger = logging.getLogger(__name__)

_QUARANTINE_DAYS = 7  # 隔离保留天数，之后才物理删除
_LOCK_KEY = "blog:reconcile:lock"

_session_factory = new_session  # seam：测试可替换


def _iter_repo_dirs() -> list[str]:
    """遍历 blog_repos 目录下所有裸仓库目录名(带 .git 后缀，不带路径)。

    只认目录：普通文件（如误建的 ``x.git`` 文件）也会 endswith(".git")，而下游对
    文件的 rmtree 会静默失败却仍删掉台账行，于是每次对账都重复隔离/清理同一个文件。
    """
    base = os.path.abspath(settings.blog_repo_dir)
    if not os.path.isdir(base):
        return []
    return [
        d
        for d in os.listdir(base)
        if d.endswith(".git")
        and not os.path.islink(os.path.join(base, d))
        and os.path.isdir(os.path.join(base, d))
    ]


@asynccontextmanager
async def _reconcile_lock() -> AsyncIterator[bool]:
    """对账批次独占。token 随调用保存，避免超时后旧任务释放新批次的锁。"""
    redis = await get_redis(_LOCK_KEY)
    if redis is None:
        yield True
        return
    token = uuid.uuid4().hex
    if not await redis.set(_LOCK_KEY, token, ex=3600, nx=True):
        yield False
        return
    try:
        yield True
    finally:
        with suppress(Exception):
            await cast(
                Awaitable[int],
                redis.eval(
                    "if redis.call('get', KEYS[1]) == ARGV[1] "
                    "then return redis.call('del', KEYS[1]) else return 0 end",
                    1,
                    _LOCK_KEY,
                    token,
                ),
            )


async def _purge_expired(
    db: AsyncSession, entry: BlogRepoQuarantine, path: str, cutoff: datetime
) -> None:
    repo_name = entry.repo_name
    try:
        async with repo_lock(repo_name, wait_s=0):
            # 扫描后系列可能重建，旧台账可能已被清除或重新隔离。
            current = await db.scalar(
                select(BlogRepoQuarantine)
                .where(
                    BlogRepoQuarantine.id == entry.id,
                    BlogRepoQuarantine.repo_name == repo_name,
                    BlogRepoQuarantine.quarantined_at < cutoff,
                )
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
            if current is None:
                return
            if await db.scalar(
                select(BlogSeries.id).where(BlogSeries.repo_name == repo_name)
            ) is not None:
                await db.delete(current)
                return
            # 只允许删除本次在当前挂载点扫描到的目录，不使用历史绝对路径做删除目标。
            if current.src_dir != path or await asyncio.to_thread(os.path.islink, path):
                logger.warning("blog 隔离路径变化，保留台账: %s", repo_name)
                return
            await run_repo_write(shutil.rmtree, path, ignore_errors=True)
            if await asyncio.to_thread(os.path.lexists, path):
                logger.warning("blog 隔离仓库删除未生效，保留台账: %s", repo_name)
                return
            await db.delete(current)
            logger.info("blog 清理超龄隔离仓库: %s", repo_name)
    except BizError as exc:
        if exc.errcode != CommonErr.TIMEOUT:
            raise
        logger.info("blog 仓库正在写入，保留下次对账: %s", repo_name)


async def reconcile_blog_repos() -> None:
    async with _reconcile_lock() as acquired:
        if not acquired:
            logger.info("blog 对账已被其他实例执行, 本次跳过")
            return
        async with await _session_factory() as db:
            await _reconcile(db)


async def _reconcile(db: AsyncSession) -> None:
    try:
        # abspath 仅字符串运算不阻塞，周任务可接受
        base = os.path.abspath(settings.blog_repo_dir)  # noqa: ASYNC240
        # 已存在的 blog_series.repo_name 集合
        live = set((await db.execute(select(BlogSeries.repo_name))).scalars().all())
        quarantined = {
            q.repo_name: q
            for q in (await db.execute(select(BlogRepoQuarantine))).scalars().all()
        }
        now = datetime.now(UTC)
        cutoff = now - timedelta(days=_QUARANTINE_DAYS)

        seen: set[str] = set()
        for name in await asyncio.to_thread(_iter_repo_dirs):
            repo_name = name[:-4]  # 去掉 .git
            seen.add(repo_name)
            q = quarantined.get(repo_name)
            if repo_name in live:
                if q is not None:
                    # 曾隔离的仓库又有了 blog_series 行（重建/恢复）→ 台账行已失效
                    await db.delete(q)
                    logger.info("blog 清理已失效的隔离台账: %s", repo_name)
                continue
            if q is None:
                # 首次发现：隔离入库（目录不动）
                db.add(
                    BlogRepoQuarantine(
                        repo_name=repo_name,
                        src_dir=os.path.join(base, name),
                        quarantined_at=now,
                    )
                )
                logger.info("blog 隔离孤儿仓库: %s", repo_name)
            elif q.quarantined_at < cutoff:
                await _purge_expired(db, q, os.path.join(base, name), cutoff)

        for repo_name, q in quarantined.items():
            if repo_name in seen:
                continue
            await db.delete(q)
            logger.info("blog 清理目录已消失的隔离台账: %s", repo_name)

        await db.commit()
    except Exception:
        await db.rollback()
        raise


register_task(SUB_JOBS.name, "reconcile_blog_repos", reconcile_blog_repos)
register_cron_job(
    job_id="reconcile_blog_repos",
    cron="0 4 * * 4",  # 每周四 04:00
    routing_key=RKEY_RECONCILE,
    fn="reconcile_blog_repos",
)
