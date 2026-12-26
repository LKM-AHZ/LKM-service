"""推送 provider 的批量与并发路径。

大群离线推送原先逐设备走一次 token 查询 + 一次 provider HTTP（``send_fcm`` 每次还重读
凭据文件、新建 httpx client）。这里钉住三件事：token 按平台分组、每个 provider 只进一次；
各设备的请求确实重叠而不是串行；并发下报出的失败仍按 token 顺序确定，不随竞态漂移。
"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.notification import apns, fcm, push_service
from app.modules.notification.models import NotificationToken


async def _device(
    db: AsyncSession, user_id: uuid.UUID, token: str, platform: str
) -> NotificationToken:
    row = NotificationToken(user_id=user_id, token=token, platform=platform)
    db.add(row)
    await db.flush()
    return row


async def test_push_many_groups_by_platform(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = uuid.uuid4()
    other = uuid.uuid4()
    android = await _device(db, user, "tok-android", "android")
    web = await _device(db, user, "tok-web", "web")
    ios = await _device(db, user, "tok-ios", "ios")
    huawei = await _device(db, user, "tok-huawei", "huawei")
    unknown = await _device(db, user, "tok-unknown", "carrier-pigeon")
    # Same id claimed by a different user must not be dispatched.
    foreign = await _device(db, other, "tok-foreign", "android")
    await db.commit()

    seen: dict[str, list[str]] = {}

    async def fake_fcm(tokens: list[str], data: dict) -> list[str]:
        seen["fcm"] = tokens
        return ["tok-web"]

    async def fake_apns(tokens: list[str], payload: dict) -> list[str]:
        seen["apns"] = tokens
        return []

    async def fake_huawei(client, tokens: list[str], payload: dict) -> None:
        seen["huawei"] = tokens

    monkeypatch.setattr(push_service, "send_fcm", fake_fcm)
    monkeypatch.setattr(push_service, "send_apns", fake_apns)
    monkeypatch.setattr(push_service, "send_notification", fake_huawei)

    dispatched = await push_service.send_chat_push_many(
        db,
        [
            (user, android.id),
            (user, web.id),
            (user, ios.id),
            (user, huawei.id),
            (user, unknown.id),
            (user, foreign.id),
        ],
        {"room_id": "grp", "message_id": "m"},
    )

    # One provider entry per platform, each carrying its whole token list. The
    # order inside a bucket follows the token row ids, so compare as sets.
    assert {name: sorted(tokens) for name, tokens in seen.items()} == {
        "fcm": ["tok-android", "tok-web"],
        "apns": ["tok-ios"],
        "huawei": ["tok-huawei"],
    }
    # Unknown platform and a device that changed owner are not dispatched.
    assert dispatched == {android.id, web.id, ios.id, huawei.id}
    # A token the provider reports dead is dropped, by primary key only.
    alive = set((await db.scalars(select(NotificationToken.token))).all())
    assert alive == {
        "tok-android",
        "tok-ios",
        "tok-huawei",
        "tok-unknown",
        "tok-foreign",
    }


async def test_push_many_does_not_delete_a_foreign_row_sharing_a_dead_token(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``(user_id, token)`` 是唯一键，但同 token 可能绑在别人身上；只删本设备那行。"""
    user, other = uuid.uuid4(), uuid.uuid4()
    mine = await _device(db, user, "shared", "android")
    theirs = await _device(db, other, "shared", "android")
    await db.commit()

    async def fake_fcm(tokens: list[str], data: dict) -> list[str]:
        return ["shared"]

    monkeypatch.setattr(push_service, "send_fcm", fake_fcm)
    monkeypatch.setattr(push_service, "send_apns", lambda *a, **k: asyncio.sleep(0, []))
    monkeypatch.setattr(
        push_service, "send_notification", lambda *a, **k: asyncio.sleep(0)
    )

    await push_service.send_chat_push_many(db, [(user, mine.id)], {"room_id": "grp"})
    remaining = set((await db.scalars(select(NotificationToken.id))).all())
    assert remaining == {theirs.id}


async def test_push_many_raises_provider_failure(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = uuid.uuid4()
    device = await _device(db, user, "tok", "android")
    await db.commit()

    async def boom(tokens: list[str], data: dict) -> list[str]:
        raise RuntimeError("FCM delivery failed (status=500)")

    monkeypatch.setattr(push_service, "send_fcm", boom)
    with pytest.raises(RuntimeError, match="status=500"):
        await push_service.send_chat_push_many(
            db, [(user, device.id)], {"room_id": "grp"}
        )


async def test_push_many_with_no_devices_touches_nothing(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*args, **kwargs):
        raise AssertionError("no provider should be entered")

    monkeypatch.setattr(push_service, "send_fcm", fail)
    monkeypatch.setattr(push_service, "send_apns", fail)
    monkeypatch.setattr(push_service, "send_notification", fail)
    assert await push_service.send_chat_push_many(db, [], {"room_id": "grp"}) == set()


# --- provider 内部并发 ---


class _Response:
    def __init__(self, status: int, body: dict) -> None:
        self.status_code, self.body = status, body

    def json(self) -> dict:
        return self.body


def _fcm_credentials(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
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
    monkeypatch.setattr(fcm.settings, "fcm_service_account_file", str(key))
    monkeypatch.setattr(fcm.jwt, "encode", lambda *args, **kwargs: "signed-assertion")


async def test_fcm_sends_overlap_and_collects_every_dead_token(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fcm_credentials(tmp_path, monkeypatch)
    tokens = [f"tok-{i}" for i in range(fcm.MAX_CONCURRENT_SENDS * 2)]
    in_flight = 0
    peak = 0

    class Client:
        def __init__(self, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            pass

        async def post(self, url: str, **kwargs):
            nonlocal in_flight, peak
            if url.endswith("/token"):
                return _Response(200, {"access_token": "bearer"})
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            token = kwargs["json"]["message"]["token"]
            if token in {"tok-1", "tok-9"}:
                return _Response(
                    404, {"error": {"details": [{"errorCode": "UNREGISTERED"}]}}
                )
            return _Response(200, {})

    monkeypatch.setattr(fcm.httpx, "AsyncClient", Client)
    assert await fcm.send_fcm(tokens, {"room_id": "grp"}) == ["tok-1", "tok-9"]
    # Serial delivery would peak at 1; a 40-token fan-out must actually overlap,
    # while staying under the cap.
    assert 1 < peak <= fcm.MAX_CONCURRENT_SENDS


async def test_fcm_failure_is_reported_in_token_order_not_race_order(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """并发下不能让"谁先返回"决定报哪个错，否则重试行为不可复现。"""
    _fcm_credentials(tmp_path, monkeypatch)

    class Client:
        def __init__(self, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            pass

        async def post(self, url: str, **kwargs):
            if url.endswith("/token"):
                return _Response(200, {"access_token": "bearer"})
            token = kwargs["json"]["message"]["token"]
            if token == "slow":
                # Fails last in wall-clock time, but comes first in token order.
                await asyncio.sleep(0.05)
                return _Response(500, {"error": {}})
            if token == "fast":
                return _Response(503, {"error": {}})
            return _Response(200, {})

    monkeypatch.setattr(fcm.httpx, "AsyncClient", Client)
    with pytest.raises(RuntimeError, match="status=500"):
        await fcm.send_fcm(["slow", "fast"], {"room_id": "grp"})


async def test_apns_sends_overlap_and_collects_every_dead_token(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "apns.p8"
    path.write_text("fake-key")
    for key, value in {
        "apns_private_key_file": str(path),
        "apns_key_id": "kid",
        "apns_team_id": "team",
        "apns_bundle_id": "org.example.app",
    }.items():
        monkeypatch.setattr(apns.settings, key, value)
    monkeypatch.setattr(apns.jwt, "encode", lambda *args, **kwargs: "signed")

    tokens = [f"tok-{i}" for i in range(apns.MAX_CONCURRENT_SENDS * 2)]
    in_flight = 0
    peak = 0

    class Client:
        def __init__(self, **kwargs) -> None:
            assert kwargs["http2"] is True

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            pass

        async def post(self, url: str, **kwargs):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            if url.endswith("tok-3"):
                return _Response(410, {"reason": "Unregistered"})
            return _Response(200, {})

    monkeypatch.setattr(apns.httpx, "AsyncClient", Client)
    assert await apns.send_apns(tokens, {"room_id": "grp"}) == ["tok-3"]
    assert 1 < peak <= apns.MAX_CONCURRENT_SENDS


async def test_apns_failure_is_reported_in_token_order_not_race_order(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "apns.p8"
    path.write_text("fake-key")
    for key, value in {
        "apns_private_key_file": str(path),
        "apns_key_id": "kid",
        "apns_team_id": "team",
        "apns_bundle_id": "org.example.app",
    }.items():
        monkeypatch.setattr(apns.settings, key, value)
    monkeypatch.setattr(apns.jwt, "encode", lambda *args, **kwargs: "signed")

    class Client:
        def __init__(self, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            pass

        async def post(self, url: str, **kwargs):
            if url.endswith("slow"):
                await asyncio.sleep(0.05)
                return _Response(500, {"reason": "InternalServerError"})
            if url.endswith("fast"):
                return _Response(503, {"reason": "ServiceUnavailable"})
            return _Response(200, {})

    monkeypatch.setattr(apns.httpx, "AsyncClient", Client)
    with pytest.raises(RuntimeError, match="status=500"):
        await apns.send_apns(["slow", "fast"], {"room_id": "grp"})
