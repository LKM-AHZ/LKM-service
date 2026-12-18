"""AUTH-owned contact proof over the internal HTTP bridge."""

from typing import Any

from app.ports.registry import get


async def verify(**payload: Any) -> None:
    await get("contact_verification").verify(**payload)
