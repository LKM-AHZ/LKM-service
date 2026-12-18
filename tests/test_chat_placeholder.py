"""Upload placeholder lifecycle: creation, no push, finalize rewrite, expiry."""

import datetime
import uuid

import pytest
from sqlalchemy import func, select

from app.config import settings
from app.db.base import now_iso
from app.db.outbox import OutboxMessage
from app.err import BizError
from app.modules.chat import message_service as messages
from app.modules.chat.models import ChatMember, ChatRoom


@pytest.fixture
async def room(db, monkeypatch):
    # 与 test_chat_messages_realtime 相同：仅给出消息总线，让 outbox 入队不被跳过。
    monkeypatch.setattr(settings, "message_bus", "pulsar")
    monkeypatch.setattr(settings, "pulsar_url", "pulsar://test.invalid:6650")
    row = ChatRoom(id="grpPlaceholder", owner_id="usrAlice", public={})
    db.add(row)
    await db.flush()
    db.add_all(
        [
            ChatMember(room_id=row.id, account_id=uid, user_id=uuid.uuid4(), role=role)
            for uid, role in (("usrAlice", "owner"), ("usrBob", "member"))
        ]
    )
    await db.commit()
    return row


async def test_placeholder_is_created_without_push(db, room):
    row = await messages.create_placeholder(
        db,
        room_id=room.id,
        sender_id="usrAlice",
        kind="uploading",
    )
    await db.commit()
    assert row.payload["x_type"] == "placeholder"
    assert row.payload["x_meta"]["placeholder_kind"] == "uploading"
    assert row.payload["x_meta"]["placeholder_expires_at"] > 0
    # Only the transport event reaches the outbox — placeholders must never
    # trigger offline push notifications.
    assert await db.scalar(select(func.count()).select_from(OutboxMessage)) == 1


async def test_placeholder_rejects_unknown_kind(db, room):
    with pytest.raises(BizError):
        await messages.create_placeholder(
            db,
            room_id=room.id,
            sender_id="usrAlice",
            kind="nope",
        )


async def test_finalize_rewrites_placeholder_row(db, room):
    placeholder = await messages.create_placeholder(
        db,
        room_id=room.id,
        sender_id="usrAlice",
        kind="uploading",
    )
    await db.commit()
    await messages.send_message(
        db,
        room_id=room.id,
        sender_id="usrAlice",
        client_msg_id="finalize:1",
        payload={
            "x_type": "messages.sync.finalize",
            "txt": "look at this",
            "x_meta": {"message_id": placeholder.id},
            "x_attachments": [{"id": "att1", "name": "a.png"}],
        },
    )
    await db.commit()
    await db.refresh(placeholder)
    assert placeholder.payload["x_type"] == "text"
    assert placeholder.payload["txt"] == "look at this"
    assert placeholder.payload["x_attachments"] == [{"id": "att1", "name": "a.png"}]
    assert "x_meta" not in placeholder.payload
    assert placeholder.edited_at is not None


async def test_finalize_rejects_other_users_placeholder(db, room):
    placeholder = await messages.create_placeholder(
        db,
        room_id=room.id,
        sender_id="usrAlice",
        kind="uploading",
    )
    await db.commit()
    with pytest.raises(BizError):
        await messages.send_message(
            db,
            room_id=room.id,
            sender_id="usrBob",
            client_msg_id="finalize:2",
            payload={
                "x_type": "messages.sync.finalize",
                "txt": "hijack",
                "x_meta": {"message_id": placeholder.id},
            },
        )


async def test_expired_placeholders_are_tombstoned(db, room):
    stale = await messages.create_placeholder(
        db,
        room_id=room.id,
        sender_id="usrAlice",
        kind="uploading",
    )
    fresh = await messages.create_placeholder(
        db,
        room_id=room.id,
        sender_id="usrAlice",
        kind="uploading",
    )
    await db.commit()
    stale.created_at = now_iso() - datetime.timedelta(hours=2)
    await db.commit()

    expired = await messages.expire_stale_placeholders(db)
    await db.commit()

    assert expired == 1
    await db.refresh(stale)
    await db.refresh(fresh)
    assert stale.deleted_at is not None
    assert stale.payload == {}
    assert fresh.deleted_at is None
