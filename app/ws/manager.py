"""API 进程侧：持有 WebSocket 连接，订阅 Redis 通道并扇出给对应 user 的对应通道。

worker 进程只 ``publish``（见 broker.py），不持有连接；连接唯一存在于 API 进程（本模块）。
Redis 订阅用常驻后台 task（幂等懒启动，首次 WS 连接时拉起），集中 ``psubscribe ws:*``
再按 ``ws:{user_id}:{channel}`` 解析出 (user_id, channel) 扇出 —— 避免每连接一条 sub 连接。

M6.7 泛化：连接表从「按 user_id」扩为「按 user_id → channel」，一次连接可订阅多个通道
（端点侧按白名单校验，见 router.py）。多 worker/多副本下每个进程各持一份连接表、各自
订阅同一模式，故扇出正确性完全依赖 Redis 广播（不共享进程内状态）。

**presence**：每实例、每用户在 Redis sorted set 保存独立租约（Redis 服务端时间，
WS 心跳每 ≤30s 续期），本实例最后一个连接断开时只移除自己的租约；查询忽略过期成员。
故障实例的租约不会被其他实例续期。Redis 不可用时退化为
本进程连接表，多副本下只反映本进程（fail-open，与 Redis 广播的降级口径一致）。
"""

import asyncio
import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable
from contextlib import suppress
from typing import Any, Protocol
from weakref import WeakValueDictionary

from app.cache import make_key
from app.redis import get_redis
from app.ws.broker import CHANNEL_UPLOAD, parse_channel

logger = logging.getLogger(__name__)

# 单连接发送上限：慢/死客户端（TCP 背压写满发送缓冲）会让 send_text 无限等，而本进程
# 所有用户共用同一条订阅 task 串行扇出 → 一个卡住的连接会拖住其他所有人的消息
_SEND_TIMEOUT_S = 5.0

#: presence（在线状态）TTL：WS 循环每 ≤30s 续期一次，留 3 倍余量容忍抖动。
_PRESENCE_TTL_S = 90


def _presence_key(user_id: uuid.UUID) -> str:
    """实例租约集合；使用新键避免滚动期间与旧版整数计数冲突。"""
    return make_key("presence", "ws-leases", user_id)


def _log_sub_task_exit(task: asyncio.Task[Any]) -> None:
    """订阅 task 结束时的兜底留痕（任务无人 await，异常否则到 GC 才冒一句警告）。"""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error(
            "ws 订阅 task 异常退出",
            exc_info=(type(exc), exc, exc.__traceback__),
        )


class Dispatcheable(Protocol):
    """Manager 只依赖的推送接口：任意能 ``await send_text(str)`` 的连接均可注册。"""

    async def send_text(self, data: str) -> None: ...


class ConnectionManager:
    """``user_id -> channel -> 连接集合`` 的活动连接表 + Redis 订阅驱动的扇出。"""

    def __init__(self) -> None:
        self._connections: dict[uuid.UUID, dict[str, set[Dispatcheable]]] = defaultdict(
            lambda: defaultdict(set)
        )
        self._lock = asyncio.Lock()
        self._sub_task: asyncio.Task[Any] | None = None
        self._start_lock = asyncio.Lock()
        self._presence_token = uuid.uuid4().hex
        self._presence_locks: WeakValueDictionary[uuid.UUID, asyncio.Lock] = (
            WeakValueDictionary()
        )

    def _presence_lock(self, user_id: uuid.UUID) -> asyncio.Lock:
        """仅串行同用户的连接变更；空闲锁自动回收，不阻塞其他用户的网络操作。"""
        return self._presence_locks.setdefault(user_id, asyncio.Lock())

    async def register(
        self,
        user_id: uuid.UUID,
        ws: Dispatcheable,
        channels: Iterable[str] = (CHANNEL_UPLOAD,),
    ) -> None:
        async with self._presence_lock(user_id):
            async with self._lock:
                for channel in channels:
                    self._connections[user_id][channel].add(ws)
            if self.has_local_connection(user_id):
                await self._refresh_presence(user_id)

    async def unregister(self, user_id: uuid.UUID, ws: Dispatcheable) -> None:
        """摘除连接的全部通道订阅（连接对象不记通道，故遍历）——幂等。"""
        async with self._presence_lock(user_id):
            async with self._lock:
                chans = self._connections.get(user_id)
                if not chans:
                    return
                for channel in list(chans):
                    chans[channel].discard(ws)
                    if not chans[channel]:
                        chans.pop(channel, None)
                if not chans:
                    self._connections.pop(user_id, None)
            if not self.has_local_connection(user_id):
                await self._remove_presence(user_id)

    async def dispatch(self, user_id: uuid.UUID, channel: str, message: str) -> None:
        """向某用户某通道的所有连接推送同一文本消息。失效连接尽力移除，不阻塞整体。"""
        async with self._lock:
            targets: list[Dispatcheable] = list(
                self._connections.get(user_id, {}).get(channel, ())
            )
        for ws in targets:
            try:
                await asyncio.wait_for(ws.send_text(message), _SEND_TIMEOUT_S)
            except Exception:
                logger.warning(
                    "ws 发送失败/超时，摘除连接 user=%s channel=%s",
                    user_id,
                    channel,
                    exc_info=True,
                )
                await self.unregister(user_id, ws)

    # ---- presence（在线状态，各实例独立续期）----

    def has_local_connection(self, user_id: uuid.UUID) -> bool:
        """本进程是否持有该用户的活连接（Redis 不可用时的回退判据）。"""
        return bool(self._connections.get(user_id))

    async def _refresh_presence(self, user_id: uuid.UUID) -> None:
        """持本地连接锁续租，避免最后一个连接摘除后在途心跳复活租约。"""
        redis = await get_redis(_presence_key(user_id))
        if redis is None:
            return
        key = _presence_key(user_id)
        try:
            seconds, micros = await redis.time()
            now = seconds + micros / 1_000_000
            pipe = redis.pipeline(transaction=True)
            pipe.zremrangebyscore(key, "-inf", now)
            pipe.zadd(key, {self._presence_token: now + _PRESENCE_TTL_S})
            pipe.expire(key, _PRESENCE_TTL_S)
            await pipe.execute()
        except Exception:
            logger.debug("presence refresh failed user=%s", user_id, exc_info=True)

    async def _remove_presence(self, user_id: uuid.UUID) -> None:
        redis = await get_redis(_presence_key(user_id))
        if redis is None:
            return
        try:
            # ZREM atomically deletes an empty set, without deleting another
            # instance's concurrently registered member.
            await redis.zrem(_presence_key(user_id), self._presence_token)
        except Exception:
            logger.debug("presence remove failed user=%s", user_id, exc_info=True)

    async def touch_presence(self, user_id: uuid.UUID) -> None:
        """只为本实例仍持有连接的用户续租；Redis 丢键时重建自己的成员。"""
        async with self._presence_lock(user_id):
            if self.has_local_connection(user_id):
                await self._refresh_presence(user_id)

    async def are_online(self, user_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
        """批量在线判定：未到期的实例租约与本地连接取并集。"""
        ids = list(dict.fromkeys(user_ids))
        if not ids:
            return set()
        online = {user_id for user_id in ids if self.has_local_connection(user_id)}

        redis = await get_redis(_presence_key(ids[0]))
        if redis is None:
            return online
        try:
            seconds, micros = await redis.time()
            now = seconds + micros / 1_000_000
            pipe = redis.pipeline(transaction=False)
            for user_id in ids:
                pipe.zcount(_presence_key(user_id), f"({now}", "+inf")
            values = await pipe.execute()
        except Exception:
            logger.debug("presence query failed", exc_info=True)
            return online
        for user_id, value in zip(ids, values, strict=False):
            try:
                if value is not None and int(value) > 0:
                    online.add(user_id)
            except (TypeError, ValueError):
                continue
        return online

    # ---- Redis 订阅驱动（生命周期）----

    async def ensure_subscription(self) -> None:
        """幂等启动全局订阅 task；已运行/启动中则跳过。"""
        if self._sub_task is not None and not self._sub_task.done():
            return
        async with self._start_lock:
            if self._sub_task is not None and not self._sub_task.done():
                return
            self._sub_task = asyncio.create_task(self._sub_loop())
            self._sub_task.add_done_callback(_log_sub_task_exit)

    async def _sub_loop(self) -> None:
        """常驻：psubscribe ``ws:*`` → 解析 (user_id, channel) → dispatch。

        非 ``ws:{user_id}:{channel}`` 或通道不在白名单的消息丢弃（见 broker.parse_channel）。
        Redis 未就绪就退避重试；订阅连接异常同样退避重连。取消即退出。
        """
        while True:
            redis = await get_redis()
            if redis is None:
                await asyncio.sleep(1)
                continue
            pubsub = redis.pubsub()
            try:
                await pubsub.psubscribe("ws:*")
                while True:
                    msg: dict[str, Any] | None = await pubsub.get_message(
                        ignore_subscribe_messages=True, timeout=1.0
                    )
                    if msg is None:
                        continue
                    if msg.get("type") != "pmessage":
                        continue
                    channel = msg.get("channel")
                    data = msg.get("data")
                    if isinstance(data, bytes):
                        data = data.decode()
                    if not isinstance(channel, str) or not isinstance(data, str):
                        continue
                    parsed = parse_channel(channel)
                    if parsed is None:
                        continue
                    await self.dispatch(parsed[0], parsed[1], data)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("ws pub/sub 异常，退避后重连")
                with suppress(Exception):
                    await pubsub.aclose()
                await asyncio.sleep(1)

    async def close(self) -> None:
        """收尾：取消订阅 task，避免泄漏 Redis 连通。幂等。"""
        task, self._sub_task = self._sub_task, None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


# 全局唯一管理器实例（进程内共享）
manager = ConnectionManager()
