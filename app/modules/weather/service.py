"""Regional routing, whole-snapshot failover and cross-worker request merging."""

import asyncio
import logging
import math
from datetime import UTC, datetime

import httpx
from redis.exceptions import RedisError

from app import singleflight
from app.config import Settings, settings
from app.secrets import reveal

from . import adapters, store
from .adapters import WeatherUnavailable
from .models import WeatherSnapshot

logger = logging.getLogger(__name__)


def region(latitude: float, longitude: float, country_code: str | None) -> str:
    # A bounding box only rejects impossible CN hints; it cannot establish CN.
    if (country_code or "").upper() == "CN" and (
        18 <= latitude <= 54 and 73 <= longitude <= 135
    ):
        return "cn"
    return "global"


def grid(latitude: float, longitude: float) -> tuple[float, float]:
    # ~5.5 km latitude grid; region/country partition prevents cross-region reuse.
    def quantize(x: float) -> float:
        return max(-180.0, min(180.0, round(math.floor(x / 0.05) * 0.05 + 0.025, 3)))

    return max(-90.0, min(90.0, quantize(latitude))), quantize(longitude)


def providers(config: Settings, area: str) -> list[str]:
    result = []
    if (
        area == "cn"
        and config.weather_qweather_host
        and (
            reveal(config.weather_qweather_key)
            or reveal(config.weather_qweather_private_key)
        )
    ):
        result.append("qweather")
    if config.weather_open_meteo_mode != "disabled":
        result.append("open-meteo")
    return result


def cache_key(lat: float, lon: float, country: str | None, lang: str) -> str:
    area = region(lat, lon, country)
    a, b = grid(lat, lon)
    return store.key(
        "snapshot", "v1", area, country or "unknown", a, b, "24h-7d-c-kmh-mm-hpa", lang
    )


async def fetch(
    lat: float,
    lon: float,
    country: str | None,
    lang: str,
    config: Settings = settings,
) -> WeatherSnapshot:
    if not config.weather_enabled:
        raise WeatherUnavailable("weather_disabled")
    cache = cache_key(lat, lon, country, lang)
    candidates = providers(config, region(lat, lon, country))

    def usable(s: WeatherSnapshot | None) -> bool:
        return s is not None and s.provider_id in candidates

    async def load() -> WeatherSnapshot:
        cached = await store.read(cache)
        now = datetime.now(UTC)
        if (
            usable(cached)
            and cached is not None
            and (now < cached.current_expires_at and now < cached.forecast_expires_at)
        ):
            return cached.for_display(now)
        async with store.lease(cache) as held:
            if not held:
                # Another worker is refreshing. Serve its prior result or wait
                # for its write, always within the outer total deadline.
                if usable(cached) and cached and now < cached.forecast_stale_until:
                    return cached.for_display(now)
                for _ in range(70):
                    await asyncio.sleep(0.1)
                    shared = await store.read(cache)
                    if usable(shared) and shared:
                        return shared.for_display()
                raise WeatherUnavailable("weather_refresh_busy", 1)
            # Recheck after acquiring: a former holder may have just filled it.
            shared = await store.read(cache)
            if (
                usable(shared)
                and shared
                and datetime.now(UTC) < shared.current_expires_at
            ):
                return shared.for_display()
            a, b = grid(lat, lon)
            async with httpx.AsyncClient(timeout=4, follow_redirects=False) as client:
                for provider in candidates:
                    try:
                        delay = await store.reserve(provider, config, 3)
                        timeout = 3.8 if provider == "qweather" else 4.0
                        async with asyncio.timeout(timeout):
                            snapshot = (
                                await adapters.qweather(
                                    client, config, a, b, lang, delay
                                )
                                if provider == "qweather"
                                else await adapters.open_meteo(client, config, a, b)
                            )
                        if (
                            snapshot.temperature is None
                            or len(snapshot.hourly) < 20
                            or len(snapshot.daily) < 7
                        ):
                            raise WeatherUnavailable("incomplete_capabilities", 300)
                        await store.write(cache, snapshot)
                        logger.info("weather provider=%s result=success", provider)
                        return snapshot.for_display()
                    except (WeatherUnavailable, TimeoutError) as error:
                        seconds = (
                            error.cooldown
                            if isinstance(error, WeatherUnavailable)
                            else 60
                        )
                        reason = (
                            error.reason
                            if isinstance(error, WeatherUnavailable)
                            else "timeout"
                        )
                        # A busy/empty quota applies to this request; don't extend
                        # it into a fleet-wide outage on every cache miss.
                        if reason not in {
                            "provider_busy",
                            "provider_budget_disabled",
                            "provider_budget_exhausted",
                            "provider_cooling_down",
                        }:
                            await store.cooldown(provider, seconds)
                        logger.warning(
                            "weather provider=%s result=%s", provider, reason
                        )
            if usable(cached) and cached and now < cached.forecast_stale_until:
                return cached.for_display()
            raise WeatherUnavailable("weather_sources_unavailable")

    try:
        # Deadline lives inside the shared task: a cancelled HTTP waiter cannot
        # leave a budget-consuming task running without its own deadline.
        async def bounded() -> WeatherSnapshot:
            async with asyncio.timeout(config.weather_request_timeout_s):
                return await load()

        return await singleflight.run(cache, bounded)
    except (RedisError, TimeoutError):
        raise WeatherUnavailable("weather_coordination_or_timeout") from None
