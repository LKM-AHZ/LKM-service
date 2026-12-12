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


async def _access_token(client: httpx.AsyncClient, credentials: dict, fingerprint: str) -> str:
    global _auth_cache
    async with _auth_lock:
        if _auth_cache and _auth_cache[0] == fingerprint and _auth_cache[2] > time.time():
            return _auth_cache[1]
        now = int(time.time())
        assertion = jwt.encode({
            "iss": credentials["client_email"],
            "scope": "https://www.googleapis.com/auth/firebase.messaging",
            "aud": "https://oauth2.googleapis.com/token", "iat": now, "exp": now + 3600,
        }, credentials["private_key"], algorithm="RS256")
        auth = await client.post("https://oauth2.googleapis.com/token", data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion,
        })
        if auth.status_code != 200:
            raise RuntimeError("FCM authentication failed")
        result = auth.json()
        bearer = result["access_token"]
        _auth_cache = (fingerprint, bearer, time.time() + max(0, int(result.get("expires_in", 3600)) - 60))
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
    invalid = []
    async with httpx.AsyncClient(timeout=10) as client:
        bearer = await _access_token(client, credentials, fingerprint)
        project = credentials["project_id"]
        for token in tokens:
            result = await client.post(f"https://fcm.googleapis.com/v1/projects/{project}/messages:send",
                headers={"Authorization": f"Bearer {bearer}"}, json={"message": {
                    "token": token,
                    "notification": {"title": "理科迷", "body": "您有一条新消息"},
                    "data": {k: str(v) for k, v in data.items() if k in {"room_id", "message_id"}},
                    "android": {"collapse_key": str(data.get("room_id", "chat"))},
                    "apns": {"headers": {"apns-collapse-id": str(data.get("room_id", "chat"))[:64]}},
                }})
            if result.status_code == 200:
                continue
            error = result.json().get("error", {})
            codes = {item.get("errorCode") for item in error.get("details", []) if isinstance(item, dict)}
            if "UNREGISTERED" in codes:
                invalid.append(token)
            else:
                raise RuntimeError(f"FCM delivery failed (status={result.status_code})")
    return invalid
