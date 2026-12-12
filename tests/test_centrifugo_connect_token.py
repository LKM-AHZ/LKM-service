"""AUTH token contract uses the same UUID subject as room capabilities."""

import jwt

from auth.config import settings
from auth.contracts import CurrentUser
from auth.router_centrifugo import ConnectIn, connect_token
from tests.conftest import auth_user_uid


async def test_connect_token_allocates_stable_opaque_account(auth_db, monkeypatch):
    user = await auth_user_uid(auth_db, username="chat-connect", nickname="Chat")
    monkeypatch.setattr(settings, "chat_transport", "centrifugo")
    monkeypatch.setattr(settings, "centrifugo_token_secret", "c" * 32)
    cur = CurrentUser(id=user.id, account_level="member", role="member")
    first = await connect_token(ConnectIn(device_id="install-a"), cur, auth_db)
    second = await connect_token(ConnectIn(device_id="install-a"), cur, auth_db)
    assert first["account_id"] == second["account_id"]
    assert str(first["account_id"]).startswith("usr")
    claims = jwt.decode(first["token"], "c" * 32, algorithms=["HS256"])
    assert claims["sub"] == str(user.id)
    assert claims["channels"] == [f"user:{user.id}"]
    assert claims["info"]["device_id"] == "install-a"
    assert claims["exp"] - claims["iat"] == 300
