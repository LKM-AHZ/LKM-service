"""Weather adapters, anonymous contract and atomic spending limits, offline."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import fakeredis.aioredis
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from app.api.capabilities import capabilities_payload
from app.config import Settings, settings
from app.modules.weather import adapters, service, store
from app.modules.weather.adapters import WeatherUnavailable
from app.modules.weather.models import (
    Attribution,
    DailyForecast,
    HourlyForecast,
    WeatherSnapshot,
    freshness,
)
from app.modules.weather.router import router


@pytest.fixture
async def weather_redis(monkeypatch: Any) -> AsyncIterator[Any]:
    redis = fakeredis.aioredis.FakeRedis()
    monkeypatch.setattr(store, "client", AsyncMock(return_value=redis))
    yield redis
    await redis.aclose()


def snapshot(provider: str = "open-meteo", age: int = 0) -> WeatherSnapshot:
    now = datetime.now(UTC)
    observed = now - timedelta(minutes=age)
    return WeatherSnapshot(
        latitude=39.925,
        longitude=116.425,
        timezone="Asia/Shanghai",
        provider_id=provider,
        temperature=20,
        weather_code=2,
        attributions=[Attribution(name=provider, url="https://example.com/")],
        licence_url="https://example.com/licence",
        observed_at=observed,
        hourly=[
            HourlyForecast(time=now + timedelta(hours=i), temperature=20)
            for i in range(24)
        ],
        daily=[
            DailyForecast(
                date=(now + timedelta(days=i)).date(), temp_max=25, temp_min=15
            )
            for i in range(7)
        ],
        **freshness(observed, observed),
    )


@pytest.mark.parametrize(
    ("lat", "lon", "country", "expected"),
    [
        (39.9, 116.4, "CN", "cn"),
        (39.9, 116.4, "cn", "cn"),
        (39.9, 116.4, None, "global"),
        (47.9, 106.9, "MN", "global"),
        (35.6, 139.6, "JP", "global"),
        (22.3, 114.1, "HK", "global"),
        (25, 121, "TW", "global"),
        (0, 0, "CN", "global"),
    ],
)
def test_region_requires_country_confirmation(
    lat: float, lon: float, country: str | None, expected: str
) -> None:
    assert service.region(lat, lon, country) == expected


async def test_quota_is_atomic_under_parallel_misses(weather_redis: Any) -> None:
    config = Settings(
        weather_open_meteo_monthly_limit=9, weather_open_meteo_daily_limit=9
    )
    results = await asyncio.gather(
        *[store.reserve("open-meteo", config, 3) for _ in range(12)],
        return_exceptions=True,
    )
    assert sum(isinstance(r, float) for r in results) == 3
    assert all(isinstance(r, (float, WeatherUnavailable)) for r in results)
    keys = await weather_redis.keys(store.key("budget", "open-meteo", "month", "*"))
    assert int(await weather_redis.get(keys[0])) == 9


async def test_domestic_budget_disabled_by_default(weather_redis: Any) -> None:
    with pytest.raises(WeatherUnavailable, match="budget_disabled"):
        await store.reserve("qweather", Settings(), 3)


async def test_paid_budget_requires_opt_in_and_money_cap(weather_redis: Any) -> None:
    config = Settings(
        weather_paid_monthly_requests=100,
        weather_paid_max_cents=6,
        weather_paid_request_cost_cents=2,
    )
    with pytest.raises(WeatherUnavailable):
        await store.reserve("qweather", config, 3)
    config.weather_allow_paid = True
    await store.reserve("qweather", config, 3)
    await weather_redis.delete(store.key("pace", "qweather"))
    with pytest.raises(WeatherUnavailable, match="budget_exhausted"):
        await store.reserve("qweather", config, 1)


async def test_global_domestic_pacing_and_cooldown(weather_redis: Any) -> None:
    config = Settings(
        weather_qweather_monthly_limit=100, weather_qweather_daily_limit=100
    )
    await store.reserve("qweather", config, 3)
    with pytest.raises(WeatherUnavailable, match="provider_busy"):
        await store.reserve("qweather", config, 3)
    await store.cooldown("open-meteo", 30)
    with pytest.raises(WeatherUnavailable, match="cooling_down"):
        await store.reserve("open-meteo", config, 3)


async def test_cross_worker_lease_never_fetches_unlocked(weather_redis: Any) -> None:
    async with store.lease("same") as first, store.lease("same") as second:
        assert first and not second
    async with store.lease("same") as third:
        assert third


async def test_cn_failure_falls_back_and_updates_source(
    weather_redis: Any, monkeypatch: Any
) -> None:
    domestic = AsyncMock(side_effect=WeatherUnavailable("rate_limited", 30))
    global_source = AsyncMock(return_value=snapshot())
    monkeypatch.setattr(adapters, "qweather", domestic)
    monkeypatch.setattr(adapters, "open_meteo", global_source)
    config = Settings(
        weather_qweather_host="test.qweatherapi.com",
        weather_qweather_key=SecretStr("test-key"),
        weather_qweather_monthly_limit=100,
        weather_qweather_daily_limit=100,
    )
    result = await service.fetch(39.92, 116.41, "CN", "zh", config)
    assert result.provider_id == "open-meteo"
    assert result.attributions[0].name == "open-meteo"
    assert domestic.await_count == global_source.await_count == 1
    await service.fetch(39.92, 116.41, "CN", "zh", config)
    assert global_source.await_count == 1  # Shared fresh cache.


async def test_concurrent_callers_share_one_upstream(
    weather_redis: Any, monkeypatch: Any
) -> None:
    async def loader(*_: Any) -> WeatherSnapshot:
        await asyncio.sleep(0.02)
        return snapshot()

    source = AsyncMock(side_effect=loader)
    monkeypatch.setattr(adapters, "open_meteo", source)
    results = await asyncio.gather(
        *[service.fetch(51.5, -0.12, "GB", "en") for _ in range(10)]
    )
    assert len(results) == 10
    assert source.await_count == 1


async def test_disabled_source_never_called_even_on_failover(
    weather_redis: Any, monkeypatch: Any
) -> None:
    source = AsyncMock()
    monkeypatch.setattr(adapters, "open_meteo", source)
    with pytest.raises(WeatherUnavailable):
        await service.fetch(
            51.5, -0.12, "GB", "en", Settings(weather_open_meteo_mode="disabled")
        )
    source.assert_not_called()


async def test_partial_domestic_data_uses_complete_global_snapshot(
    weather_redis: Any,
    monkeypatch: Any,
) -> None:
    incomplete = snapshot("qweather").model_copy(update={"hourly": []})
    monkeypatch.setattr(adapters, "qweather", AsyncMock(return_value=incomplete))
    monkeypatch.setattr(adapters, "open_meteo", AsyncMock(return_value=snapshot()))
    config = Settings(
        weather_qweather_host="test.qweatherapi.com",
        weather_qweather_key=SecretStr("test-key"),
        weather_qweather_monthly_limit=100,
        weather_qweather_daily_limit=100,
    )
    assert (
        await service.fetch(39.92, 116.41, "CN", "zh", config)
    ).provider_id == "open-meteo"


async def test_old_cache_caps_current_and_forecast_separately(
    weather_redis: Any, monkeypatch: Any
) -> None:
    old = snapshot(age=180)
    await store.write(service.cache_key(39.92, 116.41, "CN", "zh"), old)
    monkeypatch.setattr(
        adapters, "open_meteo", AsyncMock(side_effect=WeatherUnavailable("offline"))
    )
    result = await service.fetch(39.92, 116.41, "CN", "zh")
    assert result.stale
    assert result.temperature is None
    assert result.weather_code == -1
    assert result.daily
    assert old.temperature == 20  # No mutation of shared data.


async def test_corrupt_cache_is_a_miss(weather_redis: Any) -> None:
    await weather_redis.set("broken", '{"bad":true}')
    assert await store.read("broken") is None


async def test_redis_unavailable_fails_closed(monkeypatch: Any) -> None:
    monkeypatch.setattr(store.redis_client, "get_redis", AsyncMock(return_value=None))
    source = AsyncMock()
    monkeypatch.setattr(adapters, "open_meteo", source)
    with pytest.raises(WeatherUnavailable, match="coordination"):
        await service.fetch(51.5, -0.12, "GB", "en")
    source.assert_not_called()


async def test_open_meteo_nulls_codes_and_location_timezone() -> None:
    now = datetime.now(UTC)
    data = {
        "latitude": 39.9,
        "longitude": 116.4,
        "timezone": "Asia/Shanghai",
        "current": {"time": now.timestamp(), "temperature_2m": 0, "weather_code": 999},
        "hourly": {"time": [now.timestamp()], "temperature_2m": [None]},
        "daily": {"time": [datetime(2026, 12, 18, 16, tzinfo=UTC).timestamp()]},
    }
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=data))
    ) as client:
        result = await adapters.open_meteo(client, Settings(), 39.9, 116.4)
    assert result.temperature == 0
    assert result.humidity is None
    assert result.weather_code == -1
    assert result.hourly[0].temperature is None
    assert result.daily[0].date.isoformat() == "2026-12-19"
    assert result.daily[0].temp_max is None


async def test_qweather_v1_units_nulls_and_attribution() -> None:
    seen: list[httpx.Request] = []
    stamp = datetime.now(UTC).isoformat()

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        meta = {"attributions": ["https://example.com/data"]}
        if "/current/" in request.url.path:
            payload = {
                "metadata": meta,
                "validTime": stamp,
                "temperature": {"value": 20},
                "humidity": 0.6,
                "wind": {"speed": {"value": 5}},
                "condition": {"code": "302"},
            }
        elif "/hourly/" in request.url.path:
            payload = {
                "metadata": meta,
                "hours": [
                    {"forecastTime": stamp, "precipitation": {"probability": 0.4}}
                ],
            }
        else:
            payload = {
                "metadata": meta,
                "days": [
                    {
                        "forecastStartTime": "2026-12-19T00:00+08:00",
                        "temperatureMax": {"value": 25},
                        "temperatureMin": {"value": 10},
                        "daytime": {"condition": {"code": "100"}},
                    }
                ],
            }
        return httpx.Response(200, json=payload)

    config = Settings(
        weather_qweather_host="test.qweatherapi.com",
        weather_qweather_key=SecretStr("test-key"),
        weather_qweather_rps=100,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await adapters.qweather(client, config, 39.9, 116.4, "zh")
    assert len(seen) == 3
    assert all(
        r.headers["X-QW-Api-Key"] == "test-key" and "key=" not in str(r.url)
        for r in seen
    )
    assert result.wind_speed == 18
    assert result.humidity == 60
    assert result.wind_gusts is None
    assert result.weather_code == 95
    assert result.is_day is None  # Never guess 6:00–18:00 as daylight.
    assert result.hourly[0].precipitation_probability == 40
    assert any(a.url == "https://example.com/data" for a in result.attributions)


@pytest.mark.parametrize("status", [401, 403, 429, 500])
async def test_upstream_status_is_sanitized(status: int) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(status, headers={"Retry-After": "90"})
        )
    ) as client:
        with pytest.raises(WeatherUnavailable) as error:
            await adapters.get_json(
                client, "https://example.com/private", params={"key": "secret"}
            )
    assert "secret" not in str(error.value)
    if status == 429:
        assert error.value.cooldown == 90


async def test_anonymous_endpoint_validation_rate_limit_and_contract(
    weather_redis: Any,
    monkeypatch: Any,
) -> None:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    monkeypatch.setattr(service, "fetch", AsyncMock(return_value=snapshot()))
    monkeypatch.setattr(settings, "weather_anonymous_per_minute", 1)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (
            await client.post(
                "/api/v1/weather/snapshot",
                json={
                    "latitude": 91,
                    "longitude": 116,
                },
            )
        ).status_code == 422
        result = await client.post(
            "/api/v1/weather/snapshot",
            json={
                "latitude": 39.9,
                "longitude": 116.4,
                "country_code": "CN",
            },
        )
        assert result.status_code == 200
        assert result.json()["schema_version"] == 1
        assert result.json()["provider_id"] == "open-meteo"
        assert result.headers["cache-control"] == "no-store"
        limited = await client.post(
            "/api/v1/weather/snapshot",
            json={
                "latitude": 39.9,
                "longitude": 116.4,
            },
        )
        assert limited.status_code == 429
        assert "Retry-After" in limited.headers


def test_optional_capability_carries_direct_policy(monkeypatch: Any) -> None:
    monkeypatch.setattr(settings, "weather_open_meteo_mode", "disabled")
    meta = capabilities_payload()["capabilities"]["weather"]
    assert meta["enabled"] and meta["revision"] == 1
    assert not meta["direct_fallback"]


async def test_real_qweather_adapter_failure_is_not_an_exception_group() -> None:
    config = Settings(
        weather_qweather_host="test.qweatherapi.com",
        weather_qweather_key=SecretStr("test-key"),
        weather_qweather_rps=100,
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(429))
    ) as client:
        with pytest.raises(WeatherUnavailable):
            await adapters.qweather(client, config, 39.9, 116.4, "zh")


def test_licensed_mode_rejects_the_public_free_endpoint() -> None:
    with pytest.raises(ValueError, match="licensed weather"):
        Settings(weather_open_meteo_mode="licensed")
    Settings(
        weather_open_meteo_mode="licensed",
        weather_open_meteo_url="https://customer-api.open-meteo.com/v1/forecast",
    )


async def test_vendor_request_urls_and_keys_are_not_logged(caplog: Any) -> None:
    caplog.set_level("INFO", logger="httpx")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"ok": True})
        )
    ) as client:
        await adapters.get_json(
            client,
            "https://example.com/private/39.92/116.41",
            params={"apikey": "test-weather-secret"},
        )
    assert "test-weather-secret" not in caplog.text
    assert "39.92/116.41" not in caplog.text
