"""APNs token authentication over HTTP/2, with sanitized permanent token errors."""

import hashlib
import time
from pathlib import Path

import httpx
import jwt
from opentelemetry.instrumentation.utils import suppress_http_instrumentation

from app.config import settings


_provider_cache: tuple[str, str, float] | None = None


def _authorization() -> str:
    global _provider_cache
    key = Path(settings.apns_private_key_file).read_text()
    fingerprint = hashlib.sha256((key + settings.apns_team_id + settings.apns_key_id).encode()).hexdigest()
    if _provider_cache and _provider_cache[0] == fingerprint and _provider_cache[2] > time.time():
        return _provider_cache[1]
    token = jwt.encode({"iss": settings.apns_team_id, "iat": int(time.time())},
        key, algorithm="ES256", headers={"kid": settings.apns_key_id})
    _provider_cache = (fingerprint, token, time.time() + 3000)
    return token


async def send_apns(tokens: list[str], payload: dict) -> list[str]:
    if not tokens:
        return []
    if not all((settings.apns_private_key_file, settings.apns_key_id,
                settings.apns_team_id, settings.apns_bundle_id)):
        raise RuntimeError("APNs credentials missing")
    bearer = _authorization()
    host = "api.sandbox.push.apple.com" if settings.apns_sandbox else "api.push.apple.com"
    collapse = hashlib.sha256(str(payload.get("room_id", "chat")).encode()).hexdigest()
    invalid = []
    async with httpx.AsyncClient(http2=True, timeout=10) as client:
        for token in tokens:
            # Provider device tokens are URL path segments. Do not export those
            # URLs as HTTP trace attributes or raw transport exception strings.
            try:
                with suppress_http_instrumentation():
                    result = await client.post(f"https://{host}/3/device/{token}", headers={
                        "authorization": f"bearer {bearer}", "apns-topic": settings.apns_bundle_id,
                        "apns-push-type": "alert", "apns-priority": "10", "apns-collapse-id": collapse,
                    }, json={"aps": {"alert": {"title": "理科迷", "body": "您有一条新消息"}, "sound": "default"},
                             **{k: str(v) for k, v in payload.items() if k in {"room_id", "message_id"}}})
            except httpx.HTTPError:
                raise RuntimeError("APNs transport failed") from None
            if result.status_code == 200:
                continue
            reason = result.json().get("reason")
            if result.status_code == 410 or reason in {"BadDeviceToken", "DeviceTokenNotForTopic", "Unregistered"}:
                invalid.append(token)
            else:
                raise RuntimeError(f"APNs delivery failed (status={result.status_code})")
    return invalid
