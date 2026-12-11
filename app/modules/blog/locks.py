"""共享裸仓库的写锁。已配置 Redis 时，连接失败不能退回单进程锁。"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any, cast
from weakref import WeakValueDictionary

from redis.exceptions import RedisError

from app import redis as redis_client
from app.cache import make_key
from app.err import BizError, CommonErr

logger = logging.getLogger(__name__)

_local_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_RELEASE = (
    "if redis.call('get',KEYS[1])==ARGV[1] "
    "then return redis.call('del',KEYS[1]) else return 0 end"
)
_RENEW = (
    "if redis.call('get',KEYS[1])==ARGV[1] "
    "then return redis.call('expire',KEYS[1],ARGV[2]) else return 0 end"
)


async def run_repo_write[**P, T](
    fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """取消协程不会中断线程，必须等实际文件操作结束后才能交还仓库锁。"""
    task = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            with suppress(asyncio.CancelledError, Exception):
                await asyncio.shield(task)
        raise


@asynccontextmanager
async def _local_lock(key: str, wait_s: float) -> AsyncIterator[None]:
    # 仅用于未配置 Redis 的单进程环境。最后一个等待者退出后不保留仓库名。
    lock = _local_locks.setdefault(key, asyncio.Lock())
    try:
        async with asyncio.timeout(wait_s):
            await lock.acquire()
    except TimeoutError:
        raise BizError(CommonErr.TIMEOUT, "Repository is busy") from None
    try:
        yield
    finally:
        lock.release()


async def _renew(
    client: Any, key: str, token: str, ttl_s: int, lease: asyncio.Timeout
) -> None:
    """续约成功才延后本地截止时间；失去所有权时立即中止持锁协程。"""
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(ttl_s / 3)
        started = loop.time()
        try:
            renewed = await client.eval(_RENEW, 1, key, token, ttl_s)
        except Exception:
            logger.exception("blog 仓库锁续约失败: %s", key)
            renewed = False
        if lease.expired():
            return
        if not renewed:
            lease.reschedule(started)
            return
        lease.reschedule(started + ttl_s)


async def _acquire(
    client: Any, key: str, token: str, ttl_s: int, wait_s: float
) -> float:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    while True:
        started = loop.time()
        if await client.set(key, token, nx=True, ex=ttl_s):
            # 从发送 SET 的时刻计时，不能把响应耗时算成剩余租期。
            return started + ttl_s
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise BizError(CommonErr.TIMEOUT, "Repository is busy")
        await asyncio.sleep(min(0.1, remaining))


@asynccontextmanager
async def repo_lock(
    repo_name: str,
    *,
    ttl_s: int = 300,
    wait_s: float = 30.0,
) -> AsyncIterator[None]:
    key = make_key("blog", "repo-lock", repo_name)
    try:
        client = await redis_client.get_redis(key)
    except (RedisError, OSError) as exc:
        raise BizError(CommonErr.UNAVAILABLE, "Repository lock unavailable") from exc

    if client is None:
        if redis_client.is_enabled() or redis_client.is_secondary(key):
            raise BizError(CommonErr.UNAVAILABLE, "Repository lock unavailable")
        async with _local_lock(key, wait_s):
            yield
        return

    token = uuid.uuid4().hex
    try:
        expires = await _acquire(client, key, token, ttl_s, wait_s)
    except (RedisError, OSError) as exc:
        raise BizError(CommonErr.UNAVAILABLE, "Repository lock unavailable") from exc
    lease = asyncio.timeout_at(expires)
    try:
        if expires <= asyncio.get_running_loop().time():
            raise BizError(CommonErr.UNAVAILABLE, "Repository lock expired")
        async with lease:
            renewer = asyncio.create_task(_renew(client, key, token, ttl_s, lease))
            try:
                yield
            finally:
                renewer.cancel()
                await asyncio.gather(renewer, return_exceptions=True)
    except TimeoutError as exc:
        if not lease.expired():
            raise
        raise BizError(CommonErr.UNAVAILABLE, "Repository lock lost") from exc
    finally:
        # 不可误删其他副本已取得的锁。释放失败时由 TTL 兜底。
        try:
            await cast(Awaitable[int], client.eval(_RELEASE, 1, key, token))
        except Exception:
            logger.warning("blog 仓库锁释放失败: %s", key, exc_info=True)
