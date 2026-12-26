from app.config import settings
from app.modules.notification import apns


async def test_apns_http2_placeholder_and_invalid_token_cleanup(tmp_path, monkeypatch):
    path = tmp_path / "apns.p8"
    path.write_text("fake-key")
    for key, value in {
        "apns_private_key_file": str(path),
        "apns_key_id": "kid",
        "apns_team_id": "team",
        "apns_bundle_id": "org.example.app",
    }.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(apns.jwt, "encode", lambda *args, **kwargs: "signed")
    calls = []

    class Client:
        def __init__(self, **kwargs):
            assert kwargs["http2"] is True

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return self

        status_code = 410

        def json(self):
            return {"reason": "Unregistered"}

    monkeypatch.setattr(apns.httpx, "AsyncClient", Client)
    assert await apns.send_apns(
        ["dead"], {"room_id": "grp", "message_id": "m", "body": "ciphertext"}
    ) == ["dead"]
    body = calls[0][1]["json"]
    assert "ciphertext" not in str(body)
    assert body["aps"]["alert"]["body"] == "您有一条新消息"
