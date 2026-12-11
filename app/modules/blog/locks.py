"""blog 裸仓库的跨副本写锁。

RWX `/data` 允许多个 backend 副本挂同一仓库目录；git 自身有 ref 锁，但
init/delete/回填与 push 并发时仍需要应用层串行。Redis 不可用时 fail-open
（与仓库既有的 L2 语义一致），单副本部署不受影响。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from app import redis as redis_client
from app.cache import make_key
from app.err import BizError, CommonErr

_RELEASE = (
    "if redis.call('get',KEYS[1])==ARGV[1] "
    "then return redis.call('del',KEYS[1]) else return 0 end"
)


@asynccontextmanager
async def repo_lock(
    repo_name: str,
    *,
    ttl_s: int = 300,
    wait_s: float = 30.0,
) -> AsyncIterator[None]:
    key = make_key("blog", "repo-lock", repo_name)
    client = await redis_client.get_redis(key)
    if client is None:
        yield
        return

    token = uuid.uuid4().hex
    deadline = time.monotonic() + wait_s
    while not await client.set(key, token, nx=True, ex=ttl_s):
        if time.monotonic() >= deadline:
            raise BizError(CommonErr.TIMEOUT, "Repository is busy")
        await asyncio.sleep(0.1)
    try:
        yield
    finally:
        # 释放失败不能把已成功的 push 变成 500；租约 TTL 会兜底。
        with suppress(Exception):
            await client.eval(_RELEASE, 1, key, token)
