import uuid

import jwt
import pytest

from app.config import settings
from app.err import BizError
from app.modules.chat import subscription
from app.modules.chat.models import ChatMember, ChatRoom


async def test_subject_matches_connection_and_token_is_connection_bound(
    db, monkeypatch
):
    user = uuid.uuid4()
    db.add(ChatRoom(id="grpToken", owner_id="usrA", public={}))
    await db.flush()
    db.add(
        ChatMember(room_id="grpToken", account_id="usrA", user_id=user, role="owner")
    )
    await db.flush()

    async def identity(_):
        return "usrA"

    async def command(method, params):
        assert method == "presence" and params["channel"] == f"user:{user}"
        return {"presence": {"connection-a": {"user": str(user)}}}

    monkeypatch.setattr(subscription, "identity", identity)
    monkeypatch.setattr(subscription, "command", command)
    monkeypatch.setattr(settings, "centrifugo_subscription_secret", "s" * 32)
    result = await subscription.subscription_token(
        db, room_id="grpToken", user_id=user, client_id="connection-a"
    )
    claims = jwt.decode(result["token"], "s" * 32, algorithms=["HS256"])
    assert claims["sub"] == str(user)
    assert claims["channel"] == "room:grpToken"
    assert claims["client"] == "connection-a"
    assert claims["exp"] - claims["iat"] == 300
    with pytest.raises(BizError):
        await subscription.subscription_token(
            db, room_id="grpToken", user_id=user, client_id="stolen-connection"
        )


async def test_banned_identity_cannot_mint_a_room_capability(db, monkeypatch):
    async def banned(_):
        from app.err import CommonErr

        raise BizError(CommonErr.FORBIDDEN)

    async def unexpected(*args, **kwargs):
        raise AssertionError("Banned callers must not reach Centrifugo")

    monkeypatch.setattr(subscription, "identity", banned)
    monkeypatch.setattr(subscription, "command", unexpected)
    with pytest.raises(BizError):
        await subscription.subscription_token(
            db, room_id="grp", user_id=uuid.uuid4(), client_id="client"
        )
