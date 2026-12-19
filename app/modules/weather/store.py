"""Strict Redis coordination: upstream spending is fail-closed, not fail-open."""

import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from redis.exceptions import RedisError, WatchError

from app import redis as redis_client
from app.cache import make_key
from app.config import Settings

from .adapters import WeatherUnavailable
from .models import WeatherSnapshot


def key(*parts: object) -> str:
    # All coordination keys use the same routed Redis prefix.
    return make_key("weather", *parts)


async def client() -> Any:
    result = await redis_client.get_redis(key("control"))
    if result is None:
        raise WeatherUnavailable("weather_coordination_unavailable")
    return result


async def read(cache_key: str) -> WeatherSnapshot | None:
    try:
        raw = await (await client()).get(cache_key)
        return WeatherSnapshot.model_validate_json(raw) if raw else None
    except (RedisError, ValueError):
        return None


async def write(cache_key: str, snapshot: WeatherSnapshot) -> None:
    ttl = max(
        1, int((snapshot.forecast_stale_until - datetime.now(UTC)).total_seconds())
    )
    await (await client()).set(cache_key, snapshot.model_dump_json(), ex=ttl)


async def cooldown(provider: str, seconds: int) -> None:
    await (await client()).set(key("cooldown", provider), "1", ex=seconds)


async def reserve(provider: str, config: Settings, cost: int) -> float:
    """Reserve every subrequest before dispatch, return a global pacing delay.

    Reservations are deliberately never refunded: a timeout may still have been
    billed. WATCH transactions also work with supported Redis-compatible backends.
    """
    redis = await client()
    if await redis.get(key("cooldown", provider)):
        raise WeatherUnavailable("provider_cooling_down")
    now = datetime.now(UTC)
    q = provider == "qweather"
    monthly = (
        config.weather_qweather_monthly_limit
        if q
        else config.weather_open_meteo_monthly_limit
    )
    daily = (
        config.weather_qweather_daily_limit
        if q
        else config.weather_open_meteo_daily_limit
    )
    if q and config.weather_allow_paid and config.weather_paid_request_cost_cents > 0:
        extra = min(
            config.weather_paid_monthly_requests,
            config.weather_paid_max_cents // config.weather_paid_request_cost_cents,
        )
        monthly += extra
        daily = min(monthly, daily + extra)
    if monthly <= 0 or daily <= 0:
        raise WeatherUnavailable("provider_budget_disabled", 3600)
    windows = [
        ("month", now.strftime("%Y%m"), monthly, 32 * 86400),
        ("day", now.strftime("%Y%m%d"), daily, 86400 * 2),
    ]
    if not q:
        windows.extend(
            [
                ("hour", now.strftime("%Y%m%d%H"), 4500, 7200),
                ("minute", now.strftime("%Y%m%d%H%M"), 500, 120),
            ]
        )
    keys = [key("budget", provider, w[0], w[1]) for w in windows]
    pace = key("pace", provider)
    for _ in range(12):
        try:
            async with redis.pipeline(transaction=True) as pipe:
                await pipe.watch(*keys, pace)
                counts = [int(v or 0) for v in await pipe.mget(keys)]
                if any(n + cost > w[2] for n, w in zip(counts, windows, strict=True)):
                    raise WeatherUnavailable("provider_budget_exhausted", 3600)
                wall = time.time()
                start = max(wall, float(await pipe.get(pace) or 0)) if q else wall
                delay = start - wall
                if delay > 0.5:
                    raise WeatherUnavailable("provider_busy", 1)
                pipe.multi()
                for k, n, window in zip(keys, counts, windows, strict=True):
                    pipe.set(k, n + cost, ex=window[3])
                if q:
                    pipe.set(
                        pace, str(start + cost / config.weather_qweather_rps), ex=10
                    )
                await pipe.execute()
                return delay
        except WatchError:
            continue
    raise WeatherUnavailable("provider_budget_contention", 1)


async def rate_limit(subject: str, limit: int) -> None:
    redis = await client()
    bucket = key("requests", subject, int(time.time()) // 60)
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(bucket)
        pipe.expire(bucket, 120)
        count, _ = await pipe.execute()
    if count > limit:
        raise WeatherUnavailable("client_rate_limited", 60)


@asynccontextmanager
async def lease(cache_key: str) -> AsyncIterator[bool]:
    """Busy callers wait for the holder's cached result; never fetch unlocked."""
    redis = await client()
    lock_key, token = key("lease", cache_key), uuid.uuid4().hex
    held = bool(await redis.set(lock_key, token, nx=True, ex=35))
    try:
        yield held
    finally:
        if held:
            try:
                async with redis.pipeline(transaction=True) as pipe:
                    await pipe.watch(lock_key)
                    value = await pipe.get(lock_key)
                    if isinstance(value, bytes):
                        value = value.decode()
                    if value == token:
                        pipe.multi()
                        pipe.delete(lock_key)
                        await pipe.execute()
            except (RedisError, WatchError):
                pass  # A crashed/disconnected holder's lease expires by itself.
