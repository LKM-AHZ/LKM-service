"""Bounded Redis liveness fallback; authoritative live connections use presence API.

Centrifugo OSS has no disconnect webhook. Client heartbeats are authenticated and
expire individually; stale tab connections cannot keep another device alive.

Presence is read through the batch API: a 3000-member room must not cost 3000
sequential HTTP round trips just to render a member list.
"""

import time
from typing import Any

from app.config import settings
from app.modules.chat.realtime import batch, command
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


async def _presence_many(uids: list[str]) -> dict[str, dict[str, Any]]:
    """``{uid: presence map}`` for every uid; missing/failed replies map to ``{}``.

    Batch replies are ``{"<method>": <result>}``, so the presence map sits one level
    deeper than in the single-command ``result`` envelope.
    """
    ordered = list(dict.fromkeys(uids))
    if not ordered:
        return {}
    replies = await batch(
        [{"presence": {"channel": f"user:{uid}"}} for uid in ordered]
    )
    result: dict[str, dict[str, Any]] = {}
    for uid, reply in zip(ordered, replies, strict=False):
        method_reply = reply.get("presence") if isinstance(reply, dict) else None
        presence = (
            method_reply.get("presence") if isinstance(method_reply, dict) else None
        )
        # A per-reply error (channel not found, presence disabled) is not fatal:
        # that member simply reads as offline.
        result[uid] = presence if isinstance(presence, dict) else {}
    return result


async def online_users(uids: list[str]) -> set[str]:
    presence_by_uid = await _presence_many(uids)
    return {uid for uid, presence in presence_by_uid.items() if presence}


async def connections_many(uids: list[str]) -> dict[str, dict[str, Any]]:
    """Live connection maps for several users in one batched round trip."""
    return await _presence_many(uids)


async def connections(user_id: str) -> dict[str, Any]:
    result = await command("presence", {"channel": f"user:{user_id}"})
    return result.get("presence", {})
