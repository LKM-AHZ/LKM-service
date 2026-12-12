"""Durable chat events; Centrifugo is a delivery buffer, never the message store."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.bus.topics import RKEY_CHAT_REALTIME
from app.config import settings
from app.db.outbox import enqueue_outbox
from app.err import BizError, CommonErr
from app.secrets import reveal


async def command(method: str, params: dict[str, Any]) -> dict[str, Any]:
    key = reveal(settings.centrifugo_api_key)
    if not key:
        raise RuntimeError("Centrifugo API is not configured")
    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.post(
            f"{settings.centrifugo_url.rstrip('/')}/api/{method}",
            headers={"X-API-Key": key},
            json=params,
        )
        # Do not include provider bodies (which may contain credentials/payloads).
        if response.status_code != 200:
            raise RuntimeError("Centrifugo API request failed")
        data = response.json()
        if not isinstance(data, dict) or data.get("error"):
            raise RuntimeError("Centrifugo rejected command")
        return data.get("result", {})


async def publish(room_id: str, event: str, payload: dict[str, Any]) -> None:
    await command("publish", {
        "channel": f"room:{room_id}",
        "data": {"event": event, **payload},
        "skip_history": event == "typing",
        **({"idempotency_key": payload["event_id"]} if payload.get("event_id") else {}),
    })


async def ensure_unsubscribed(room_id: str, user_id: str) -> None:
    await command("unsubscribe", {"user": user_id, "channel": f"room:{room_id}"})
    # Subscription JWTs are bound to a connection id; closing it also invalidates
    # any previously minted room tokens, including malicious resubscribe attempts.
    await command("disconnect", {
        "user": user_id,
        "disconnect": {"code": 3014, "reason": "Chat permissions changed"},
    })


async def enqueue_realtime(
    db: AsyncSession, *, room_id: str, event: str, payload: dict[str, Any]
) -> None:
    if not settings.message_bus_enabled:
        raise BizError(CommonErr.UNAVAILABLE, "Chat outbox requires a message bus")
    await enqueue_outbox(db, RKEY_CHAT_REALTIME, {
        "fn": "publish_chat_realtime",
        "args": [room_id, event, json.dumps(payload, ensure_ascii=False)],
    }, event_id=uuid.uuid4().hex)
