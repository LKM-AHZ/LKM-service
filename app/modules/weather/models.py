"""Provider-independent weather wire contract (Celsius, km/h, mm and hPa)."""

from datetime import UTC, date, datetime, timedelta
from typing import Literal, TypedDict
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field


class WeatherModel(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)


class HourlyForecast(WeatherModel):
    time: datetime
    temperature: float | None = None
    weather_code: int = -1
    precipitation_probability: float | None = None
    is_day: bool | None = None


class DailyForecast(WeatherModel):
    date: date
    weather_code: int = -1
    temp_max: float | None = None
    temp_min: float | None = None
    precipitation_probability: float | None = None
    precipitation_sum: float | None = None
    uv_index_max: float | None = None
    wind_speed_max: float | None = None
    sunrise: datetime | None = None
    sunset: datetime | None = None


class Attribution(WeatherModel):
    name: str
    url: str


class WeatherSnapshot(WeatherModel):
    schema_version: int = 1
    latitude: float
    longitude: float
    timezone: str
    provider_id: Literal["open-meteo", "qweather"]
    attributions: list[Attribution]
    licence_url: str
    temperature: float | None = None
    apparent_temperature: float | None = None
    humidity: float | None = None
    wind_speed: float | None = None
    wind_direction: float | None = None
    wind_gusts: float | None = None
    precipitation: float | None = None
    pressure: float | None = None
    cloud_cover: float | None = None
    weather_code: int = -1
    is_day: bool | None = None
    hourly: list[HourlyForecast] = Field(default_factory=list)
    daily: list[DailyForecast] = Field(default_factory=list)
    observed_at: datetime | None = None
    fetched_at: datetime
    current_expires_at: datetime
    current_stale_until: datetime
    forecast_expires_at: datetime
    forecast_stale_until: datetime
    stale: bool = False

    def for_display(self, now: datetime | None = None) -> "WeatherSnapshot":
        now = now or datetime.now(UTC)
        current_valid = now < self.current_stale_until
        forecast_valid = now < self.forecast_stale_until
        # Copy, never mutate the shared cache entry. Expired metrics cannot leak
        # into the UI just because forecasts remain usable for longer.
        updates: dict[str, object] = {
            "stale": now >= self.current_expires_at or now >= self.forecast_expires_at,
            "hourly": [
                h
                for h in self.hourly
                if forecast_valid and h.time >= now - timedelta(hours=1)
            ],
            "daily": [
                d
                for d in self.daily
                if forecast_valid
                and d.date >= now.astimezone(ZoneInfo(self.timezone)).date()
            ],
        }
        if not current_valid:
            for name in (
                "temperature",
                "apparent_temperature",
                "humidity",
                "wind_speed",
                "wind_direction",
                "wind_gusts",
                "precipitation",
                "pressure",
                "cloud_cover",
                "is_day",
            ):
                updates[name] = None
            updates["weather_code"] = -1
        return self.model_copy(update=updates)


class Freshness(TypedDict):
    fetched_at: datetime
    current_expires_at: datetime
    current_stale_until: datetime
    forecast_expires_at: datetime
    forecast_stale_until: datetime


def freshness(observed: datetime | None, now: datetime) -> Freshness:
    anchor = min(observed, now) if observed else now
    return {
        "fetched_at": now,
        "current_expires_at": min(
            now + timedelta(minutes=20), anchor + timedelta(minutes=20)
        ),
        "current_stale_until": anchor + timedelta(hours=2),
        "forecast_expires_at": now + timedelta(hours=1),
        "forecast_stale_until": now + timedelta(hours=6),
    }
