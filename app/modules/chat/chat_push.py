"""Per-device chat notifications: no plaintext or ciphertext leaves the chat domain."""

from sqlalchemy import func, select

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
from app.modules.chat.presence import connections
from app.ports import interaction, notification


def should_notify(room_type: str, state: ChatMemberState | None, mentioned: bool) -> bool:
    if state and state.break_until and state.break_until > now_iso():
        return False
    level = state.notify_level if state and state.notify_level is not None else 3
    # Desktop: 0=none, 1=mentions, 2=direct/mentions, 3=all.
    return level > 0 and (level == 3 or mentioned or (room_type == "direct" and level >= 2))


async def deliver_chat_push(message_id: str) -> None:
    db = await new_worker_session()
    try:
        message = await db.get(ChatMessage, message_id)
        if not message or message.deleted_at or message.kind != "message":
            return
        room = await db.get(ChatRoom, message.room_id)
        if not room or room.deleted_at:
            return
        members = list((await db.scalars(select(ChatMember).where(
            ChatMember.room_id == room.id, ChatMember.left_at.is_(None),
        ))).all())
        sender = next((m for m in members if m.account_id == message.sender_id), None)
        # Do not inspect encrypted bodies. Mention hints are opaque routing metadata.
        mentions = message.payload.get("x_members_mentioned", [])
        if not isinstance(mentions, list):
            mentions = []
        for member in members:
            if member.account_id == message.sender_id:
                continue
            state = await db.get(ChatMemberState, (room.id, member.account_id))
            read = await db.get(ChatReadCursor, (room.id, member.account_id))
            if read and read.read_seq >= message.seq:
                continue
            if not should_notify(room.type, state, member.account_id in mentions):
                continue
            if sender and (await interaction.is_blocked_either_direction(db, member.user_id, sender.user_id)
                           or await interaction.is_muted(db, member.user_id, sender.user_id)):
                continue
            live = await connections(str(member.user_id))
            live_devices = {str((c.get("conn_info") or {}).get("device_id", "")) for c in live.values()}
            devices = await notification.list_push_devices(db, member.user_id)
            for device in devices:
                if device.device_id and device.device_id in live_devices:
                    continue
                # Claim lock lasts until the provider result is durably recorded.
                await db.execute(select(func.pg_advisory_xact_lock(
                    func.hashtextextended(f"chat-push:{message_id}:{device.id}", 0))))
                if await db.get(ChatPushDelivery, (message_id, device.id)):
                    continue
                # Re-check membership after acquiring a possibly contended device lock.
                current = await db.get(ChatMember, (room.id, member.account_id), populate_existing=True)
                if not current or current.left_at:
                    continue
                payload = {"room_id": room.id, "message_id": message.id}
                if await notification.send_chat_push(db, member.user_id, device.id, payload):
                    db.add(ChatPushDelivery(message_id=message_id, device_id=device.id))
                await db.commit()
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    finally:
        await db.close()
