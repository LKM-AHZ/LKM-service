"""Durable chat events; Centrifugo is a delivery buffer, never the message store.

Fan-out to a large room must not cost one HTTP round trip per member: ``batch`` packs
several commands into a single request and ``broadcast`` publishes identical data to
many channels at once. Both are chunked so a 3000-member room never builds one
enormous request body.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.bus.topics import RKEY_CHAT_REALTIME
from app.config import settings
from app.db.outbox import enqueue_outbox
from app.err import BizError, CommonErr
from app.secrets import reveal

# Centrifugo has no documented hard cap on batch/broadcast size; these keep a single
# request body bounded and let one failed chunk degrade without losing the rest.
BATCH_CHUNK = 100
BROADCAST_CHUNK = 500


def _api_url(method: str) -> str:
    return f"{settings.centrifugo_url.rstrip('/')}/api/{method}"


def _headers() -> dict[str, str]:
    key = reveal(settings.centrifugo_api_key)
    if not key:
        raise RuntimeError("Centrifugo API is not configured")
    return {"X-API-Key": key}


async def _post(method: str, body: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.post(_api_url(method), headers=_headers(), json=body)
        # Do not include provider bodies (which may contain credentials/payloads).
        if response.status_code != 200:
            raise RuntimeError("Centrifugo API request failed")
        data = response.json()
        if not isinstance(data, dict) or data.get("error"):
            raise RuntimeError("Centrifugo rejected command")
        return data


async def command(method: str, params: dict[str, Any]) -> dict[str, Any]:
    data = await _post(method, params)
    return data.get("result", {})


async def batch(
    commands: Sequence[dict[str, Any]], *, parallel: bool = True
) -> list[dict[str, Any]]:
    """Run ``commands`` (each ``{"<method>": {params}}``) in chunked ``/api/batch`` calls.

    Returns every reply in request order. Individual replies may carry their own
    ``error``; callers that care must inspect the reply they asked for.
    """
    replies: list[dict[str, Any]] = []
    for start in range(0, len(commands), BATCH_CHUNK):
        chunk = list(commands[start : start + BATCH_CHUNK])
        data = await _post("batch", {"commands": chunk, "parallel": parallel})
        chunk_replies = data.get("replies")
        if not isinstance(chunk_replies, list):
            raise RuntimeError("Centrifugo batch returned no replies")
        replies.extend(chunk_replies)
    return replies


async def broadcast(
    channels: Sequence[str], data: dict[str, Any], **options: Any
) -> None:
    """Publish the same ``data`` to every channel in chunked ``/api/broadcast`` calls."""
    for start in range(0, len(channels), BROADCAST_CHUNK):
        chunk = list(channels[start : start + BROADCAST_CHUNK])
        await command("broadcast", {"channels": chunk, "data": data, **options})


async def publish(room_id: str, event: str, payload: dict[str, Any]) -> None:
    await command(
        "publish",
        {
            "channel": f"room:{room_id}",
            "data": {"event": event, **payload},
            "skip_history": event == "typing",
            **(
                {"idempotency_key": payload["event_id"]}
                if payload.get("event_id")
                else {}
            ),
        },
    )


async def ensure_unsubscribed(room_id: str, user_id: str) -> None:
    await command("unsubscribe", {"user": user_id, "channel": f"room:{room_id}"})
    # Subscription JWTs are bound to a connection id; closing it also invalidates
    # any previously minted room tokens, including malicious resubscribe attempts.
    await command(
        "disconnect",
        {
            "user": user_id,
            "disconnect": {"code": 3014, "reason": "Chat permissions changed"},
        },
    )


async def enqueue_realtime(
    db: AsyncSession, *, room_id: str, event: str, payload: dict[str, Any]
) -> None:
    if not settings.message_bus_enabled:
        raise BizError(CommonErr.UNAVAILABLE, "Chat outbox requires a message bus")
    await enqueue_outbox(
        db,
        RKEY_CHAT_REALTIME,
        {
            "fn": "publish_chat_realtime",
            "args": [room_id, event, json.dumps(payload, ensure_ascii=False)],
        },
        event_id=uuid.uuid4().hex,
    )
