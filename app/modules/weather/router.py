"""Anonymous, independently rate-limited weather reads; coordinates use a body."""

import hashlib
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from redis.exceptions import RedisError

from app.config import settings

from . import service, store
from .adapters import WeatherUnavailable
from .models import WeatherSnapshot

router = APIRouter(prefix="/weather", tags=["weather"])


class WeatherRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    country_code: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    language: Literal["zh", "en"] = "en"


@router.post("/snapshot", response_model=WeatherSnapshot)
async def snapshot(
    body: WeatherRequest, request: Request, response: Response
) -> WeatherSnapshot:
    if not settings.weather_enabled:
        raise HTTPException(503, "weather_disabled")
    # ASGI's client address is already normalized by the trusted-proxy layer.
    # Never trust an arbitrary X-Forwarded-For supplied to this endpoint.
    peer = request.client.host if request.client else "unknown"
    subject = hashlib.sha256(peer.encode()).hexdigest()[:24]
    try:
        await store.rate_limit(subject, settings.weather_anonymous_per_minute)
        result = await service.fetch(
            body.latitude, body.longitude, body.country_code, body.language
        )
    except WeatherUnavailable as error:
        code = 429 if error.reason == "client_rate_limited" else 503
        raise HTTPException(
            code,
            error.reason,
            headers={
                "Retry-After": str(error.cooldown),
                "X-Weather-Direct-Fallback": "1"
                if error.reason == "weather_coordination_unavailable"
                else "0",
            },
        ) from None
    except RedisError:
        raise HTTPException(
            503,
            "weather_coordination_unavailable",
            headers={"X-Weather-Direct-Fallback": "1"},
        ) from None
    response.headers["Cache-Control"] = "no-store"
    return result
