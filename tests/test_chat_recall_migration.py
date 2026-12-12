"""Historical recalls must remain redacted after an application upgrade."""

import datetime as dt
import importlib.util
import uuid
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from app.db.base import now_iso
from app.modules.chat.models import (
    ChatInvite,
    ChatMember,
    ChatMessage,
    ChatMessageIndex,
    ChatMessagePin,
    ChatRoom,
)


def _upgrade(connection):
    path = (Path(__file__).resolve().parents[1] / "alembic/versions"
            / "0008_chat_recall_redaction.py")
    spec = importlib.util.spec_from_file_location("chat_recall_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with Operations.context(MigrationContext.configure(connection)):
        module.upgrade()


async def test_upgrade_redacts_existing_and_nested_copies_without_crossing_rooms(db):
    db.add_all([ChatRoom(id=rid, owner_id="usrAlice", public={})
                for rid in ("grpOne", "grpTwo")])
    await db.flush()
    rows = [ChatMessage(id="original", room_id="grpOne", sender_id="usrAlice",
        seq=1, client_msg_id="original", kind="message",
        payload={"txt": "old recalled body"}, legacy_head={"txt": "old"},
        deleted_at=now_iso(), recalled_by="usrAlice")]
    for seq, (message_id, target, room_id, event) in enumerate([
        ("edit", "original", "grpOne", "messages.update"),
        ("nested", "edit", "grpOne", "messages.sync.file"),
        ("foreign", "original", "grpTwo", "messages.update"),
        ("ordinary", "original", "grpOne", "text"),
    ], start=2):
        rows.append(ChatMessage(id=message_id, room_id=room_id,
            sender_id="usrAlice", seq=seq, client_msg_id=message_id,
            kind="edit" if event != "text" else "message",
            payload={"x_type": event, "txt": "copy",
                     "x_meta": {"message_id": target}},
            legacy_head={"txt": "copy"}))
    db.add_all(rows)
    for row in rows:
        db.add(ChatMessageIndex(account_id=uuid.uuid4(), room_id=row.room_id,
            message_id=row.id, content="cached body", message_json=row.payload))
        db.add(ChatMessagePin(room_id=row.room_id, message_id=row.id,
            pinned_by=uuid.uuid4(), message_json=row.payload))
    await db.commit()
    async with db.bind.begin() as connection:
        await connection.run_sync(_upgrade)
        await connection.run_sync(_upgrade)
    for row in rows:
        await db.refresh(row)
    for row in rows[:3]:
        assert row.payload == {} and row.legacy_head is None
        assert row.deleted_at is not None
    for row in rows[3:]:
        assert row.payload["txt"] == "copy" and row.deleted_at is None
    for model in (ChatMessageIndex, ChatMessagePin):
        remaining = set((await db.scalars(select(model.message_id))).all())
        assert remaining == {"foreign", "ordinary"}


async def test_upgrade_revokes_only_invites_created_before_member_removal(db):
    stamp = now_iso()
    user_id = uuid.uuid4()
    db.add(ChatRoom(id="grpInvites", owner_id="usrAlice", public={}))
    await db.flush()
    db.add(ChatMember(room_id="grpInvites", account_id="usrBob", user_id=user_id,
                      role="member", left_at=stamp))
    old = [ChatInvite(room_id="grpInvites", inviter_id=uuid.uuid4(),
            invitee_id=user_id, status=status,
            created_at=stamp - dt.timedelta(seconds=1))
           for status in ("pending", "accepted")]
    fresh = ChatInvite(room_id="grpInvites", inviter_id=uuid.uuid4(),
        invitee_id=user_id, status="pending",
        created_at=stamp + dt.timedelta(seconds=1))
    db.add_all([*old, fresh])
    await db.commit()
    async with db.bind.begin() as connection:
        await connection.run_sync(_upgrade)
    for invitation in [*old, fresh]:
        await db.refresh(invitation)
    assert all(invitation.status == "revoked" for invitation in old)
    assert fresh.status == "pending"
