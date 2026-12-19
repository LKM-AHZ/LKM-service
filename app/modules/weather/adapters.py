"""Explicit provider adapters; errors never include credentials or request URLs."""

import asyncio
import logging
import math
import time
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
import jwt
from opentelemetry.instrumentation.utils import suppress_instrumentation

from app.config import Settings
from app.secrets import reveal

from .models import (
    Attribution,
    DailyForecast,
    HourlyForecast,
    WeatherSnapshot,
    freshness,
)

_sensitive_request = ContextVar("weather_sensitive_request", default=False)


class _WeatherRequestFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # httpx's normal INFO record contains the full URL, including exact
        # provider coordinates and Open-Meteo customer query credentials.
        return not _sensitive_request.get()


logging.getLogger("httpx").addFilter(_WeatherRequestFilter())


class WeatherUnavailable(Exception):
    def __init__(self, reason: str, cooldown: int = 60) -> None:
        self.reason = reason
        self.cooldown = max(1, min(cooldown, 86400))
        super().__init__(reason)


def number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def instant(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(UTC) if result.tzinfo else None
    except ValueError:
        return None


WMO_CODES = frozenset(
    {
        0,
        1,
        2,
        3,
        45,
        48,
        51,
        53,
        55,
        56,
        57,
        61,
        63,
        65,
        66,
        67,
        71,
        73,
        75,
        77,
        80,
        81,
        82,
        85,
        86,
        95,
        96,
        99,
    }
)


def wmo_code(value: Any) -> int:
    n = number(value)
    return int(n) if n in WMO_CODES else -1


def qweather_code(value: Any) -> int:
    """Map provider conditions into the app's canonical WMO condition set."""
    code = str(value)
    explicit = {
        "100": 0,
        "150": 0,
        "101": 2,
        "102": 1,
        "103": 2,
        "151": 2,
        "152": 1,
        "153": 2,
        "104": 3,
        "300": 80,
        "301": 81,
        "350": 80,
        "351": 81,
        "302": 95,
        "303": 95,
        "304": 99,
        "305": 61,
        "306": 63,
        "307": 65,
        "308": 65,
        "309": 51,
        "310": 65,
        "311": 65,
        "312": 65,
        "313": 66,
        "314": 63,
        "315": 65,
        "316": 65,
        "317": 65,
        "318": 65,
        "399": 61,
        "400": 71,
        "401": 73,
        "402": 75,
        "403": 75,
        "404": 77,
        "405": 77,
        "406": 77,
        "407": 85,
        "408": 73,
        "409": 75,
        "410": 75,
        "456": 77,
        "457": 85,
        "499": 71,
        "500": 45,
        "501": 45,
        "509": 48,
        "510": 48,
        "514": 48,
        "515": 48,
    }
    return explicit.get(code, -1)


async def get_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    try:
        token = _sensitive_request.set(True)
        try:
            with suppress_instrumentation():
                response = await client.get(url, params=params, headers=headers)
        finally:
            _sensitive_request.reset(token)
        if response.status_code in (401, 402, 403):
            raise WeatherUnavailable("credentials_or_quota", 3600)
        if response.status_code == 429:
            retry = number(response.headers.get("Retry-After"))
            raise WeatherUnavailable("rate_limited", int(retry or 60))
        if response.status_code != 200:
            raise WeatherUnavailable("upstream_status")
        data = response.json()
        if not isinstance(data, dict):
            raise WeatherUnavailable("invalid_payload")
        if data.get("error") or str(data.get("code", "200")) != "200":
            raise WeatherUnavailable("upstream_business_error", 300)
        return data
    except (httpx.HTTPError, ValueError) as exc:
        # Suppress request-bearing httpx exception context from log handlers.
        raise WeatherUnavailable(type(exc).__name__) from None


async def open_meteo(
    client: httpx.AsyncClient,
    config: Settings,
    lat: float,
    lon: float,
) -> WeatherSnapshot:
    params: dict[str, Any] = {
        "latitude": lat,
        "longitude": lon,
        "timezone": "auto",
        "timeformat": "unixtime",
        "forecast_days": 7,
        "forecast_hours": 24,
        "wind_speed_unit": "kmh",
        "temperature_unit": "celsius",
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
        "wind_speed_10m,wind_direction_10m,wind_gusts_10m,precipitation,"
        "pressure_msl,cloud_cover,weather_code,is_day",
        "hourly": "temperature_2m,weather_code,precipitation_probability,is_day",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
        "precipitation_probability_max,precipitation_sum,uv_index_max,"
        "wind_speed_10m_max,sunrise,sunset",
    }
    if reveal(config.weather_open_meteo_key):
        params["apikey"] = reveal(config.weather_open_meteo_key)
    data = await get_json(client, config.weather_open_meteo_url, params=params)
    try:
        current = data["current"]
        timezone = data["timezone"]
        zone = ZoneInfo(timezone)
        now = datetime.now(UTC)

        def timestamp(value: Any) -> datetime | None:
            n = number(value)
            return datetime.fromtimestamp(n, UTC) if n is not None else None

        def series(block: dict[str, Any], key: str, index: int) -> float | None:
            values = block.get(key, [])
            return number(values[index]) if index < len(values) else None

        hourly = []
        h = data.get("hourly", {})
        for i, raw in enumerate(h.get("time", [])):
            t = timestamp(raw)
            if t is not None:
                flag = series(h, "is_day", i)
                hourly.append(
                    HourlyForecast(
                        time=t,
                        temperature=series(h, "temperature_2m", i),
                        weather_code=wmo_code(series(h, "weather_code", i)),
                        precipitation_probability=series(
                            h, "precipitation_probability", i
                        ),
                        is_day=None if flag is None else flag == 1,
                    )
                )
        daily = []
        d = data.get("daily", {})
        for i, raw in enumerate(d.get("time", [])):
            t = timestamp(raw)
            if t is not None:
                daily.append(
                    DailyForecast(
                        date=t.astimezone(zone).date(),
                        weather_code=wmo_code(series(d, "weather_code", i)),
                        temp_max=series(d, "temperature_2m_max", i),
                        temp_min=series(d, "temperature_2m_min", i),
                        precipitation_probability=series(
                            d, "precipitation_probability_max", i
                        ),
                        precipitation_sum=series(d, "precipitation_sum", i),
                        uv_index_max=series(d, "uv_index_max", i),
                        wind_speed_max=series(d, "wind_speed_10m_max", i),
                        sunrise=timestamp(series(d, "sunrise", i)),
                        sunset=timestamp(series(d, "sunset", i)),
                    )
                )
        observed = timestamp(current.get("time"))
        return WeatherSnapshot(
            latitude=data.get("latitude", lat),
            longitude=data.get("longitude", lon),
            timezone=timezone,
            provider_id="open-meteo",
            attributions=[
                Attribution(name="Open-Meteo.com", url="https://open-meteo.com/")
            ],
            licence_url="https://open-meteo.com/en/licence",
            temperature=number(current.get("temperature_2m")),
            apparent_temperature=number(current.get("apparent_temperature")),
            humidity=number(current.get("relative_humidity_2m")),
            wind_speed=number(current.get("wind_speed_10m")),
            wind_direction=number(current.get("wind_direction_10m")),
            wind_gusts=number(current.get("wind_gusts_10m")),
            precipitation=number(current.get("precipitation")),
            pressure=number(current.get("pressure_msl")),
            cloud_cover=number(current.get("cloud_cover")),
            weather_code=wmo_code(current.get("weather_code")),
            is_day=None if current.get("is_day") is None else current["is_day"] == 1,
            observed_at=observed,
            hourly=hourly,
            daily=daily,
            **freshness(observed, now),
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        raise WeatherUnavailable("invalid_open_meteo_payload", 300) from None


def qweather_headers(config: Settings) -> dict[str, str]:
    key = reveal(config.weather_qweather_private_key)
    if key:
        if not all(
            (
                config.weather_qweather_key_id,
                config.weather_qweather_project_id,
                config.weather_qweather_developer_id,
            )
        ):
            raise WeatherUnavailable("qweather_configuration", 3600)
        try:
            token = jwt.encode(
                {
                    "iss": config.weather_qweather_developer_id,
                    "sub": config.weather_qweather_project_id,
                    "iat": int(time.time()) - 30,
                    "exp": int(time.time()) + 300,
                },
                key,
                algorithm="EdDSA",
                headers={"kid": config.weather_qweather_key_id},
            )
        except (ValueError, jwt.PyJWTError):
            raise WeatherUnavailable("qweather_configuration", 3600) from None
        return {"Authorization": f"Bearer {token}"}
    return {"X-QW-Api-Key": reveal(config.weather_qweather_key)}


async def qweather(
    client: httpx.AsyncClient,
    config: Settings,
    lat: float,
    lon: float,
    lang: str,
    start_delay: float = 0,
) -> WeatherSnapshot:
    host = urlsplit(f"https://{config.weather_qweather_host}")
    if not host.hostname or not host.hostname.endswith(".qweatherapi.com"):
        raise WeatherUnavailable("qweather_configuration", 3600)
    headers = qweather_headers(config)

    async def fetch(kind: str, slot: int, **extra: Any) -> dict[str, Any]:
        await asyncio.sleep(start_delay + slot / config.weather_qweather_rps)
        return await get_json(
            client,
            f"https://{host.hostname}/weather/v1/{kind}/{lat}/{lon}",
            params={"lang": lang, "localTime": "true", **extra},
            headers=headers,
        )

    # Structured concurrency cancels sibling requests on failure. All three
    # requests are budgeted atomically before this function is entered.
    try:
        async with asyncio.TaskGroup() as group:
            current_task = group.create_task(fetch("current", 0))
            hourly_task = group.create_task(fetch("hourly", 1, hours=24))
            daily_task = group.create_task(fetch("daily", 2, days=7))
    except* WeatherUnavailable as errors:
        raise WeatherUnavailable(
            "qweather_upstream",
            max(getattr(e, "cooldown", 60) for e in errors.exceptions),
        ) from None
    data, h, d = current_task.result(), hourly_task.result(), daily_task.result()

    def get(obj: Any, *path: str) -> Any:
        for part in path:
            if not isinstance(obj, dict):
                return None
            obj = obj.get(part)
        return obj

    def metric(obj: Any, *path: str, scale: float = 1) -> float | None:
        n = number(get(obj, *path))
        return None if n is None else n * scale

    def daylight(raw: Any) -> bool | None:
        t = instant(raw)
        if t is None:
            return None
        for day in d.get("days", []):
            rise = instant(get(day, "astro", "sunrise"))
            setting = instant(get(day, "astro", "sunset"))
            if (
                rise is not None
                and setting is not None
                and (
                    rise.astimezone(ZoneInfo("Asia/Shanghai")).date()
                    == t.astimezone(ZoneInfo("Asia/Shanghai")).date()
                )
            ):
                return rise <= t < setting
        return None

    try:
        now = datetime.now(UTC)
        observed = instant(data.get("validTime"))
        hourly = [
            HourlyForecast(
                time=t,
                temperature=metric(x, "temperature", "value"),
                weather_code=qweather_code(get(x, "condition", "code")),
                precipitation_probability=metric(
                    x, "precipitation", "probability", scale=100
                ),
                is_day=daylight(x["forecastTime"]),
            )
            for x in h.get("hours", [])
            if (t := instant(x.get("forecastTime"))) is not None
        ]
        daily = []
        for x in d.get("days", []):
            start = datetime.fromisoformat(
                x["forecastStartTime"].replace("Z", "+00:00")
            )
            day, night = x.get("daytime", {}), x.get("nighttime", {})
            probabilities = [
                n
                for n in (
                    metric(day, "precipitation", "probability", scale=100),
                    metric(night, "precipitation", "probability", scale=100),
                )
                if n is not None
            ]
            gusts = [
                n
                for n in (
                    metric(day, "wind", "speed", "value", scale=3.6),
                    metric(night, "wind", "speed", "value", scale=3.6),
                )
                if n is not None
            ]
            day_amount = metric(day, "precipitation", "amount", "value")
            night_amount = metric(night, "precipitation", "amount", "value")
            daily.append(
                DailyForecast(
                    date=start.date(),
                    weather_code=qweather_code(get(day, "condition", "code")),
                    temp_max=metric(x, "temperatureMax", "value"),
                    temp_min=metric(x, "temperatureMin", "value"),
                    precipitation_probability=max(probabilities)
                    if probabilities
                    else None,
                    uv_index_max=number(x.get("uvIndexMax")),
                    wind_speed_max=max(gusts) if gusts else None,
                    precipitation_sum=(
                        day_amount + night_amount
                        if day_amount is not None and night_amount is not None
                        else None
                    ),
                    sunrise=instant(get(x, "astro", "sunrise")),
                    sunset=instant(get(x, "astro", "sunset")),
                )
            )
        # This adapter is selected only for confirmed CN locations; no GeoAPI
        # lookup or forbidden location-data cache is required for its timezone.
        attributions = {"https://www.qweather.com/"}
        for payload in (data, h, d):
            for url in get(payload, "metadata", "attributions") or []:
                if isinstance(url, str) and url.startswith("https://"):
                    attributions.add(url)
        return WeatherSnapshot(
            latitude=lat,
            longitude=lon,
            timezone="Asia/Shanghai",
            provider_id="qweather",
            attributions=[
                Attribution(
                    name="QWeather" if url == "https://www.qweather.com/" else url,
                    url=url,
                )
                for url in sorted(attributions)
            ],
            licence_url="https://dev.qweather.com/en/terms/",
            temperature=metric(data, "temperature", "value"),
            apparent_temperature=metric(data, "feelsLike", "value"),
            humidity=metric(data, "humidity", scale=100),
            wind_speed=metric(data, "wind", "speed", "value", scale=3.6),
            wind_direction=metric(data, "wind", "direction", "degree"),
            wind_gusts=metric(data, "windGust", "value", scale=3.6),
            precipitation=metric(data, "precipitation", "amount", "value"),
            pressure=metric(data, "pressure", "value"),
            cloud_cover=metric(data, "cloudCover", scale=100),
            weather_code=qweather_code(get(data, "condition", "code")),
            is_day=daylight(data.get("validTime")),
            observed_at=observed,
            hourly=hourly,
            daily=daily,
            **freshness(observed, now),
        )
    except (KeyError, TypeError, ValueError):
        raise WeatherUnavailable("invalid_qweather_payload", 300) from None
