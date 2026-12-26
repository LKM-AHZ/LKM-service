"""PG ordering, transactional outbox and ACL regressions."""

import asyncio
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.db.outbox import OutboxMessage
from app.err import BizError, CommonErr
from app.modules.chat import message_service as messages
from app.modules.chat.models import ChatMember, ChatMessage, ChatRoom


@pytest.fixture
async def room(db, monkeypatch):
    # 聊天传输已固定为 Centrifugo，无 chat_transport / chat_writes_enabled 开关；
    # 这里只需给出消息总线，让 outbox 入队不被 gate 跳过。
    monkeypatch.setattr(settings, "message_bus", "pulsar")
    monkeypatch.setattr(settings, "pulsar_url", "pulsar://test.invalid:6650")
    row = ChatRoom(id="grpOrdered", owner_id="usrAlice", public={})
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


async def test_concurrent_sends_and_duplicate_retries_share_one_sequence(db, room):
    engine = create_async_engine(db.bind.url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def send(key):
        async with factory() as session:
            row = await messages.send_message(
                session,
                room_id=room.id,
                sender_id="usrAlice",
                client_msg_id=key,
                payload={"txt": key},
            )
            await session.commit()
            return row.id, row.seq

    try:
        results = await asyncio.gather(send("a"), send("b"), send("a"))
    finally:
        await engine.dispose()
    assert results[0] == results[2]
    assert {seq for _, seq in results} == {1, 2}
    assert await db.scalar(select(func.count()).select_from(ChatMessage)) == 2
    # Each committed message has both a transport event and a push event.
    assert await db.scalar(select(func.count()).select_from(OutboxMessage)) == 4


async def test_failed_send_rolls_back_message_seq_and_outbox(db, room):
    await messages.send_message(
        db,
        room_id=room.id,
        sender_id="usrAlice",
        client_msg_id="rollback",
        payload={"txt": "not committed"},
    )
    await db.rollback()
    assert await db.scalar(select(func.count()).select_from(ChatMessage)) == 0
    assert await db.scalar(select(func.count()).select_from(OutboxMessage)) == 0
    await db.refresh(room)
    assert room.last_seq == 0


async def test_history_sync_and_read_cursor_remain_ordered(db, room):
    for n in range(5):
        await messages.send_message(
            db,
            room_id=room.id,
            sender_id="usrAlice",
            client_msg_id=str(n),
            payload={"txt": str(n)},
        )
    assert (
        await messages.mark_read(db, room_id=room.id, account_id="usrBob", seq=4) == 4
    )
    assert (
        await messages.mark_read(db, room_id=room.id, account_id="usrBob", seq=1) == 4
    )
    page = await messages.list_messages(
        db, room_id=room.id, account_id="usrBob", limit=2
    )
    older = await messages.list_messages(
        db, room_id=room.id, account_id="usrBob", before_seq=page[-1].seq, limit=2
    )
    assert [m.seq for m in page + older] == [5, 4, 3, 2]
    synced = await messages.sync_rooms(db, account_id="usrBob", cursors={room.id: 3})
    assert [m["seq"] for m in synced[room.id]["messages"]] == [4, 5]


async def test_acl_and_recall_are_visible_after_original_cursor(db, room):
    row = await messages.send_message(
        db,
        room_id=room.id,
        sender_id="usrAlice",
        client_msg_id="original",
        payload={"txt": "private"},
    )
    with pytest.raises(BizError):
        await messages.recall_message(
            db, room_id=room.id, message_id=row.id, actor_id="usrBob"
        )
    with pytest.raises(BizError):
        await messages.list_messages(db, room_id=room.id, account_id="usrOutsider")
    await messages.recall_message(
        db, room_id=room.id, message_id=row.id, actor_id="usrAlice"
    )
    assert messages.message_json(row)["payload"] == {}
    sync = await messages.sync_rooms(db, account_id="usrBob", cursors={room.id: 1})
    assert sync[room.id]["messages"][0]["kind"] == "recall"
    assert sync[room.id]["messages"][0]["payload"]["x_meta"]["message_id"] == row.id


async def test_database_rejects_duplicate_seq_and_client_key(db, room):
    from sqlalchemy.exc import IntegrityError

    original = await messages.send_message(
        db,
        room_id=room.id,
        sender_id="usrAlice",
        client_msg_id="unique",
        payload={"txt": "hello"},
    )
    await db.commit()
    for seq, key in ((original.seq, "another"), (original.seq + 1, "unique")):
        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                db.add(
                    ChatMessage(
                        id=str(uuid.uuid4()),
                        room_id=room.id,
                        sender_id="usrAlice",
                        seq=seq,
                        client_msg_id=key,
                        kind="message",
                        payload={"txt": "duplicate"},
                    )
                )
                await db.flush()


async def test_kick_revokes_old_invites_and_requires_a_fresh_pending_invite(
    db, room, monkeypatch
):
    from app.err import CommonErr
    from app.modules.chat import room_service
    from app.modules.chat.models import ChatInvite

    bob = await db.get(ChatMember, (room.id, "usrBob"))
    alice = await db.get(ChatMember, (room.id, "usrAlice"))
    old = ChatInvite(
        room_id=room.id,
        inviter_id=alice.user_id,
        invitee_id=bob.user_id,
        status="accepted",
    )
    db.add(old)
    await db.flush()
    await room_service.set_member(db, room.id, "usrAlice", "usrBob", remove=True)

    async def identity(_user_id):
        return "usrBob"

    monkeypatch.setattr(room_service, "identity", identity)
    with pytest.raises(BizError) as denied:
        await room_service.join_room(db, room.id, bob.user_id)
    assert denied.value.errcode == CommonErr.FORBIDDEN
    await db.refresh(old)
    assert old.status == "revoked"
    db.add(
        ChatInvite(
            room_id=room.id,
            inviter_id=alice.user_id,
            invitee_id=bob.user_id,
            status="pending",
        )
    )
    await db.flush()
    await room_service.join_room(db, room.id, bob.user_id)
    assert bob.left_at is None


async def test_recall_redacts_edit_and_attachment_copies_and_rejects_further_mutations(
    db, room
):
    original = await messages.send_message(
        db,
        room_id=room.id,
        sender_id="usrAlice",
        client_msg_id="original",
        payload={"txt": "first"},
    )
    copies = []
    for n, event in enumerate(("messages.update", "messages.sync.file")):
        copies.append(
            await messages.send_message(
                db,
                room_id=room.id,
                sender_id="usrAlice",
                client_msg_id=f"edit-{n}",
                payload={
                    "x_type": event,
                    "txt": "secret copy",
                    "x_meta": {"message_id": original.id},
                },
            )
        )
    with pytest.raises(BizError) as nested:
        await messages.send_message(
            db,
            room_id=room.id,
            sender_id="usrAlice",
            client_msg_id="nested-edit",
            payload={
                "x_type": "messages.update",
                "txt": "nested copy",
                "x_meta": {"message_id": copies[0].id},
            },
        )
    assert nested.value.errcode == CommonErr.INVALID_INPUT
    await messages.recall_message(
        db, room_id=room.id, message_id=original.id, actor_id="usrAlice"
    )
    synced = await messages.sync_rooms(db, account_id="usrBob", cursors={room.id: 0})
    assert all(not m["payload"] for m in synced[room.id]["messages"][:-1])
    for copy in copies:
        await db.refresh(copy)
        assert copy.payload == {} and copy.deleted_at is not None
        assert messages.message_json(copy)["payload"] == {}
    with pytest.raises(BizError):
        await messages.send_message(
            db,
            room_id=room.id,
            sender_id="usrAlice",
            client_msg_id="after-recall",
            payload={
                "x_type": "messages.update",
                "txt": "resurrect",
                "x_meta": {"message_id": original.id},
            },
        )
