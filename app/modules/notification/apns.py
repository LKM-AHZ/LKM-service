"""APNs token authentication over HTTP/2, with sanitized permanent token errors."""

import asyncio
import hashlib
import time
from pathlib import Path

import httpx
import jwt
from opentelemetry.instrumentation.utils import suppress_http_instrumentation

from app.config import settings

_provider_cache: tuple[str, str, float] | None = None

#: APNs takes one device token per request, so a large room still costs one
#: round trip per device. Overlap them, bounded so a 3000-member room cannot
#: open thousands of HTTP/2 streams at once.
MAX_CONCURRENT_SENDS = 20


def _authorization() -> str:
    global _provider_cache
    key = Path(settings.apns_private_key_file).read_text()
    fingerprint = hashlib.sha256(
        (key + settings.apns_team_id + settings.apns_key_id).encode()
    ).hexdigest()
    if (
        _provider_cache
        and _provider_cache[0] == fingerprint
        and _provider_cache[2] > time.time()
    ):
        return _provider_cache[1]
    token = jwt.encode(
        {"iss": settings.apns_team_id, "iat": int(time.time())},
        key,
        algorithm="ES256",
        headers={"kid": settings.apns_key_id},
    )
    _provider_cache = (fingerprint, token, time.time() + 3000)
    return token


async def send_apns(tokens: list[str], payload: dict) -> list[str]:
    if not tokens:
        return []
    if not all(
        (
            settings.apns_private_key_file,
            settings.apns_key_id,
            settings.apns_team_id,
            settings.apns_bundle_id,
        )
    ):
        raise RuntimeError("APNs credentials missing")
    # Key file read and ES256 signing are blocking IO; keep them off the loop.
    bearer = await asyncio.to_thread(_authorization)
    host = (
        "api.sandbox.push.apple.com" if settings.apns_sandbox else "api.push.apple.com"
    )
    collapse = hashlib.sha256(str(payload.get("room_id", "chat")).encode()).hexdigest()
    async with httpx.AsyncClient(http2=True, timeout=10) as client:
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_SENDS)

        async def deliver(token: str) -> str | None:
            async with semaphore:
                # Provider device tokens are URL path segments. Do not export those
                # URLs as HTTP trace attributes or raw transport exception strings.
                try:
                    with suppress_http_instrumentation():
                        result = await client.post(
                            f"https://{host}/3/device/{token}",
                            headers={
                                "authorization": f"bearer {bearer}",
                                "apns-topic": settings.apns_bundle_id,
                                "apns-push-type": "alert",
                                "apns-priority": "10",
                                "apns-collapse-id": collapse,
                            },
                            json={
                                "aps": {
                                    "alert": {
                                        "title": "理科迷",
                                        "body": "您有一条新消息",
                                    },
                                    "sound": "default",
                                },
                                **{
                                    k: str(v)
                                    for k, v in payload.items()
                                    if k in {"room_id", "message_id"}
                                },
                            },
                        )
                except httpx.HTTPError:
                    raise RuntimeError("APNs transport failed") from None
            if result.status_code == 200:
                return None
            reason = result.json().get("reason")
            if result.status_code == 410 or reason in {
                "BadDeviceToken",
                "DeviceTokenNotForTopic",
                "Unregistered",
            }:
                return token
            # Raised outside the semaphore: a failure must not hold a slot.
            raise RuntimeError(f"APNs delivery failed (status={result.status_code})")

        # return_exceptions lets every in-flight request finish before we report,
        # so nothing is left running unobserved. The failure raised afterwards is
        # the first one in token order, not whichever request lost the race.
        outcomes = await asyncio.gather(
            *(deliver(token) for token in tokens), return_exceptions=True
        )
    invalid: list[str] = []
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome is not None:
            invalid.append(outcome)
    return invalid
