import datetime

from app.modules.chat.chat_push import should_notify as _should_notify
from app.modules.chat.models import ChatMemberState


def test_group_mentions_and_do_not_disturb():
    state = ChatMemberState(room_id="grp", account_id="usr", notify_level=1)
    assert not _should_notify("group", state, False)
    assert _should_notify("group", state, True)
    state.break_until = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
        hours=1
    )
    assert not _should_notify("direct", state, True)
    state.break_until = None
    state.notify_level = 0
    assert not _should_notify("direct", state, True)


async def test_device_delivery_is_claimed_once_in_postgres(db, monkeypatch):
    import uuid

    from sqlalchemy import select

    from app.modules.chat import chat_push
    from app.modules.chat.models import (
        ChatMember,
        ChatMessage,
        ChatPushDelivery,
        ChatRoom,
    )
    from app.ports.notification import PushDevice

    sender, recipient = uuid.uuid4(), uuid.uuid4()
    devices = [PushDevice(uuid.uuid4(), "phone"), PushDevice(uuid.uuid4(), "tablet")]
    db.add(ChatRoom(id="push-room", type="group", owner_id="sender", public={}))
    await db.flush()
    db.add_all(
        [
            ChatMember(room_id="push-room", account_id="sender", user_id=sender),
            ChatMember(room_id="push-room", account_id="recipient", user_id=recipient),
            ChatMessage(
                id="push-message",
                room_id="push-room",
                sender_id="sender",
                seq=1,
                payload={},
                client_msg_id="push-client-message",
            ),
        ]
    )
    await db.commit()
    dispatched = []

    async def session():
        return db

    async def presence(user_ids):
        return {}

    async def hidden(*args, **kwargs):
        return set()

    async def list_devices(*args):
        return {recipient: devices}

    async def send(db, pairs, payload):
        dispatched.append((pairs, payload))
        return {device_id for _, device_id in pairs}

    monkeypatch.setattr(chat_push, "new_worker_session", session)
    monkeypatch.setattr(chat_push, "connections_many", presence)
    monkeypatch.setattr(chat_push.interaction, "list_ids_hiding_actor", hidden)
    monkeypatch.setattr(
        chat_push.notification, "list_push_devices_for_users", list_devices
    )
    monkeypatch.setattr(chat_push.notification, "send_chat_push_many", send)
    await chat_push.deliver_chat_push("push-message")
    await chat_push.deliver_chat_push("push-message")
    assert len(dispatched) == 1
    assert {device_id for _, device_id in dispatched[0][0]} == {d.id for d in devices}
    deliveries = (await db.scalars(select(ChatPushDelivery))).all()
    assert len(deliveries) == 2
