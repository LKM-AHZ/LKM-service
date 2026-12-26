import json

from app.config import settings
from app.modules.notification import fcm


async def test_fcm_v1_strips_content_and_returns_unregistered_tokens(
    tmp_path, monkeypatch
):
    key = tmp_path / "fcm.json"
    key.write_text(
        json.dumps(
            {
                "client_email": "svc@example.test",
                "private_key": "fake",
                "project_id": "project",
            }
        )
    )
    monkeypatch.setattr(settings, "fcm_service_account_file", str(key))
    monkeypatch.setattr(fcm.jwt, "encode", lambda *args, **kwargs: "signed-assertion")
    calls = []

    class Response:
        def __init__(self, status, body):
            self.status_code, self.body = status, body

        def json(self):
            return self.body

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            calls.append((url, kwargs))
            if url.endswith("/token"):
                return Response(200, {"access_token": "bearer"})
            return Response(
                404, {"error": {"details": [{"errorCode": "UNREGISTERED"}]}}
            )

    monkeypatch.setattr(fcm.httpx, "AsyncClient", Client)
    assert await fcm.send_fcm(
        ["dead-device"], {"room_id": "grp", "message_id": "m"}
    ) == ["dead-device"]
    assert (
        calls[-1][0] == "https://fcm.googleapis.com/v1/projects/project/messages:send"
    )
    assert calls[-1][1]["json"]["message"]["data"] == {
        "room_id": "grp",
        "message_id": "m",
    }
