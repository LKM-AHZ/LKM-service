"""Short-lived, connection-bound room capabilities; UUID subjects match AUTH."""

import datetime
import time
import uuid

import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.err import BizError, CommonErr
from app.modules.chat.message_service import identity, require_member
from app.modules.chat.realtime import command
from app.secrets import reveal


async def subscription_token(
    db: AsyncSession,
    *,
    room_id: str,
    user_id: uuid.UUID,
    client_id: str,
) -> dict[str, str]:
    account_id = await identity(user_id)
    await require_member(db, room_id, account_id, lock=True)
    secret = reveal(settings.centrifugo_subscription_secret)
    if len(secret) < 32:
        raise BizError(CommonErr.UNAVAILABLE, "Subscription signing key missing")
    # A caller cannot bind a capability to another user's connection.
    result = await command("presence", {"channel": f"user:{user_id}"})
    presence = result.get("presence", {})
    info = presence.get(client_id)
    if not info or info.get("user") != str(user_id):
        raise BizError(CommonErr.FORBIDDEN, "Active owned connection required")
    now = int(time.time())
    expires = now + 300
    token = jwt.encode(
        {
            "sub": str(user_id),
            "channel": f"room:{room_id}",
            "client": client_id,
            "iat": now,
            "exp": expires,
            "info": {"account_id": account_id},
        },
        secret,
        algorithm="HS256",
    )
    return {
        "token": token,
        "expires_at": datetime.datetime.fromtimestamp(
            expires, datetime.UTC
        ).isoformat(),
    }
