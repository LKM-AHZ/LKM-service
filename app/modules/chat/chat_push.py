"""Per-device chat notifications: no plaintext or ciphertext leaves the chat domain.

A large room fans out to thousands of members, so every per-member lookup is
prefetched in bulk (member state, read cursors, block/mute relations, presence,
push devices), deliveries are committed in batches instead of once per device,
and the provider dispatch itself is grouped by platform per batch.
"""

import uuid

from sqlalchemy import String, cast, column, func, literal, select
from sqlalchemy.dialects.postgresql import ARRAY

from app.db.base import now_iso
from app.db.session import new_worker_session
from app.modules.chat.models import (
    ChatMember,
    ChatMemberState,
    ChatMessage,
    ChatPushDelivery,
    ChatReadCursor,
    ChatRoom,
)
from app.modules.chat.presence import connections_many
from app.ports import interaction, notification

# Devices are claimed and committed in chunks: the advisory lock is transaction
# scoped, so one commit per device would mean one round trip per device.
DELIVERY_CHUNK = 100


def should_notify(
    room_type: str, state: ChatMemberState | None, mentioned: bool
) -> bool:
    if state and state.break_until and state.break_until > now_iso():
        return False
    level = state.notify_level if state and state.notify_level is not None else 3
    # Desktop: 0=none, 1=mentions, 2=direct/mentions, 3=all.
    return level > 0 and (
        level == 3 or mentioned or (room_type == "direct" and level >= 2)
    )


async def deliver_chat_push(message_id: str) -> None:
    db = await new_worker_session()
    try:
        message = await db.get(ChatMessage, message_id)
        if not message or message.deleted_at or message.kind != "message":
            return
        room = await db.get(ChatRoom, message.room_id)
        if not room or room.deleted_at:
            return
        members = list(
            (
                await db.scalars(
                    select(ChatMember).where(
                        ChatMember.room_id == room.id,
                        ChatMember.left_at.is_(None),
                    )
                )
            ).all()
        )
        sender = next((m for m in members if m.account_id == message.sender_id), None)
        # Do not inspect encrypted bodies. Mention hints are opaque routing metadata.
        mentions = message.payload.get("x_members_mentioned", [])
        if not isinstance(mentions, list):
            mentions = []
        recipients = [m for m in members if m.account_id != message.sender_id]
        if not recipients:
            return

        account_ids = [m.account_id for m in recipients]
        states = {
            row.account_id: row
            for row in (
                await db.scalars(
                    select(ChatMemberState).where(
                        ChatMemberState.room_id == room.id,
                        ChatMemberState.account_id.in_(account_ids),
                    )
                )
            ).all()
        }
        read_seqs = dict(
            (
                await db.execute(
                    select(ChatReadCursor.account_id, ChatReadCursor.read_seq).where(
                        ChatReadCursor.room_id == room.id,
                        ChatReadCursor.account_id.in_(account_ids),
                    )
                )
            ).all()
        )

        candidates = [
            m
            for m in recipients
            if (read_seqs.get(m.account_id) or 0) < message.seq
            and should_notify(
                room.type, states.get(m.account_id), m.account_id in mentions
            )
        ]
        if not candidates:
            return

        if sender:
            hidden = await interaction.list_ids_hiding_actor(
                db,
                actor_id=sender.user_id,
                candidate_ids=[m.user_id for m in candidates],
            )
            candidates = [m for m in candidates if m.user_id not in hidden]
            if not candidates:
                return

        presence_by_user = await connections_many([str(m.user_id) for m in candidates])
        devices_by_user = await notification.list_push_devices_for_users(
            db, [m.user_id for m in candidates]
        )

        # (member, device) pairs whose device is not already live on this message.
        pending: list[tuple[ChatMember, notification.PushDevice]] = []
        for member in candidates:
            live = presence_by_user.get(str(member.user_id), {})
            live_devices = {
                str((c.get("conn_info") or {}).get("device_id", ""))
                for c in live.values()
            }
            for device in devices_by_user.get(member.user_id, ()):
                if device.device_id and device.device_id in live_devices:
                    continue
                pending.append((member, device))

        payload = {"room_id": room.id, "message_id": message.id}
        for start in range(0, len(pending), DELIVERY_CHUNK):
            chunk = pending[start : start + DELIVERY_CHUNK]
            device_ids = [device.id for _, device in chunk]
            # Claim locks last until the provider results are durably recorded.
            # One statement for the whole chunk, in a stable order so two workers
            # racing on the same message cannot deadlock each other.
            devices = (
                func.unnest(cast(sorted(str(d) for d in device_ids), ARRAY(String)))
                .table_valued(column("device_id", String))
                .render_derived(name="devices")
            )
            lock_key = literal("chat-push:") + message_id + ":" + devices.c.device_id
            await db.execute(
                select(func.pg_advisory_xact_lock(func.hashtextextended(lock_key, 0)))
                .select_from(devices)
                .order_by(devices.c.device_id)
            )
            delivered = set(
                (
                    await db.scalars(
                        select(ChatPushDelivery.device_id).where(
                            ChatPushDelivery.message_id == message_id,
                            ChatPushDelivery.device_id.in_(device_ids),
                        )
                    )
                ).all()
            )
            # Re-check membership after acquiring the possibly contended device locks.
            # populate_existing: the session may still hold a pre-lock member row.
            current = {
                row.account_id: row
                for row in (
                    await db.scalars(
                        select(ChatMember)
                        .where(
                            ChatMember.room_id == room.id,
                            ChatMember.account_id.in_([m.account_id for m, _ in chunk]),
                        )
                        .execution_options(populate_existing=True)
                    )
                ).all()
            }
            pairs: list[tuple[uuid.UUID, uuid.UUID]] = []
            for member, device in chunk:
                if device.id in delivered:
                    continue
                row = current.get(member.account_id)
                if row is None or row.left_at:
                    continue
                pairs.append((member.user_id, device.id))
            if pairs:
                # One call for the whole chunk: tokens are fetched once and each
                # provider is entered once, instead of once per device.
                for device_id in await notification.send_chat_push_many(
                    db, pairs, payload
                ):
                    db.add(ChatPushDelivery(message_id=message_id, device_id=device_id))
            await db.commit()
    except BaseException:
        await db.rollback()
        raise
    finally:
        await db.close()
