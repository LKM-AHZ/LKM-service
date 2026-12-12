"""Bounded Redis liveness fallback; authoritative live connections use presence API.

Centrifugo OSS has no disconnect webhook. Client heartbeats are authenticated and
expire individually; stale tab connections cannot keep another device alive.
"""

import time
from typing import Any

from app.config import settings
from app.modules.chat.realtime import command
from app.redis import get_redis


def _key(user_id: str) -> str:
    return f"lkm:{settings.env}:chat:online:{user_id}"


async def on_connect(user_id: str, conn_id: str) -> None:
    redis = await get_redis(_key(user_id))
    if redis is None:
        raise RuntimeError("Chat presence Redis unavailable")
    key = _key(user_id)
    async with redis.pipeline(transaction=True) as pipe:
        pipe.zadd(key, {conn_id: time.time() + settings.chat_presence_ttl_s})
        pipe.zremrangebyscore(key, "-inf", time.time())
        pipe.expire(key, settings.chat_presence_ttl_s * 2)
        await pipe.execute()


async def on_disconnect(user_id: str, conn_id: str) -> None:
    redis = await get_redis(_key(user_id))
    if redis is not None:
        await redis.zrem(_key(user_id), conn_id)


async def online_users(uids: list[str]) -> set[str]:
    result = set()
    for uid in set(uids):
        data = await command("presence", {"channel": f"user:{uid}"})
        if data.get("presence"):
            result.add(uid)
    return result


async def connections(user_id: str) -> dict[str, Any]:
    result = await command("presence", {"channel": f"user:{user_id}"})
    return result.get("presence", {})
