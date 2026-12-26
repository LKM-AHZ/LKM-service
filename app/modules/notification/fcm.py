"""FCM HTTP v1; private service account credentials never enter a push payload."""

import asyncio
import hashlib
import json
import time
from pathlib import Path

import httpx
import jwt

from app.config import settings

_auth_cache: tuple[str, str, float] | None = None
_auth_lock = asyncio.Lock()

#: HTTP v1 sends one message per request, so a large room still costs one round
#: trip per device. The requests are independent: overlap them instead of paying
#: each latency in series. Bounded so a 3000-member room cannot open thousands
#: of sockets at once.
MAX_CONCURRENT_SENDS = 20


async def _access_token(
    client: httpx.AsyncClient, credentials: dict, fingerprint: str
) -> str:
    global _auth_cache
    async with _auth_lock:
        if (
            _auth_cache
            and _auth_cache[0] == fingerprint
            and _auth_cache[2] > time.time()
        ):
            return _auth_cache[1]
        now = int(time.time())
        assertion = jwt.encode(
            {
                "iss": credentials["client_email"],
                "scope": "https://www.googleapis.com/auth/firebase.messaging",
                "aud": "https://oauth2.googleapis.com/token",
                "iat": now,
                "exp": now + 3600,
            },
            credentials["private_key"],
            algorithm="RS256",
        )
        auth = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
        )
        if auth.status_code != 200:
            raise RuntimeError("FCM authentication failed")
        result = auth.json()
        bearer = result["access_token"]
        _auth_cache = (
            fingerprint,
            bearer,
            time.time() + max(0, int(result.get("expires_in", 3600)) - 60),
        )
        return bearer


async def send_fcm(tokens: list[str], data: dict) -> list[str]:
    if not tokens:
        return []
    if not settings.fcm_service_account_file:
        raise RuntimeError("FCM credentials missing")
    # 凭据文件读取是阻塞 IO，放线程池，避免卡住事件循环。
    raw = await asyncio.to_thread(Path(settings.fcm_service_account_file).read_bytes)
    credentials = json.loads(raw)
    fingerprint = hashlib.sha256(raw).hexdigest()
    async with httpx.AsyncClient(timeout=10) as client:
        bearer = await _access_token(client, credentials, fingerprint)
        project = credentials["project_id"]
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_SENDS)

        async def deliver(token: str) -> str | None:
            async with semaphore:
                result = await client.post(
                    f"https://fcm.googleapis.com/v1/projects/{project}/messages:send",
                    headers={"Authorization": f"Bearer {bearer}"},
                    json={
                        "message": {
                            "token": token,
                            "notification": {
                                "title": "理科迷",
                                "body": "您有一条新消息",
                            },
                            "data": {
                                k: str(v)
                                for k, v in data.items()
                                if k in {"room_id", "message_id"}
                            },
                            "android": {
                                "collapse_key": str(data.get("room_id", "chat"))
                            },
                            "apns": {
                                "headers": {
                                    "apns-collapse-id": str(
                                        data.get("room_id", "chat")
                                    )[:64]
                                }
                            },
                        }
                    },
                )
            if result.status_code == 200:
                return None
            error = result.json().get("error", {})
            codes = {
                item.get("errorCode")
                for item in error.get("details", [])
                if isinstance(item, dict)
            }
            if "UNREGISTERED" in codes:
                return token
            # Raised outside the semaphore: a failure must not hold a slot.
            raise RuntimeError(f"FCM delivery failed (status={result.status_code})")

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
