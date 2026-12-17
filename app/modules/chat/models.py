"""Authoritative chat storage plus existing invitations, MLS and UI metadata.

Room/topic and usr account identifiers remain opaque legacy strings. User UUIDs
are auth-owned logical references; the business DB has no cross-realm FK.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UTCDateTime, UUIDPrimaryKeyMixin, now_iso

#: 群聊成员上限（默认）。单房间可用 ``ChatRoom.max_members`` 单独放宽。
DEFAULT_MAX_MEMBERS = 3000

#: 群号起始值；8 位起步，避免和短房间 id 混淆，也留出手输的容错空间。
ROOM_NUMBER_START = 10_000_000

#: 群号序列。挂在 metadata 上而不是列上，这样 ``create_all``（测试）也会建它，
#: 而 ``room_number`` 仍由 ``create_room`` 只给群聊显式取号——私聊不该有群号。
room_number_seq = sa.Sequence(
    "chat_room_number_seq",
    start=ROOM_NUMBER_START,
    increment=1,
    metadata=Base.metadata,
)


class ChatInvite(UUIDPrimaryKeyMixin, Base):
    """一条聊天室邀请；接受后由被邀请人的客户端自行加入对应房间。"""

    __tablename__: str = "chat_invites"
    __table_args__: tuple[Any, ...] = (
        Index("ix_chat_invites_invitee_status", "invitee_id", "status"),
        Index("ix_chat_invites_room_invitee", "room_id", "invitee_id"),
    )

    room_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # 房间展示名由邀请方客户端带上：被邀请人尚未加入房间时无法读取房间详情。
    room_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    inviter_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    invitee_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    role: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending"
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    responded_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )


class ChatGroup(UUIDPrimaryKeyMixin, Base):
    """用户自建的房间分组（服务端原本没有分组概念，桌面只存本地）。"""

    __tablename__: str = "chat_groups"
    __table_args__: tuple[Any, ...] = (
        Index("ix_chat_groups_account", "account_id", "order_index"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    color: Mapped[str | None] = mapped_column(String(32), nullable=True)
    icon: Mapped[str | None] = mapped_column(String(200), nullable=True)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class ChatGroupRoom(Base):
    """分组 → 房间的有序关联。"""

    __tablename__: str = "chat_group_rooms"
    __table_args__: tuple[Any, ...] = (
        Index("ix_chat_group_rooms_room", "room_id"),
    )

    group_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("chat_groups.id", ondelete="CASCADE"),
        primary_key=True,
    )
    room_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ChatMemberState(Base):
    """成员级本地状态：通知级别、聊天休息截止、房间昵称、禁言截止。

    键是 **聊天 uid**（``usr…``）而不是账号 UUID：桌面成员行与禁言接口都以 uid
    标识成员，按 uid 存可直接合并，无需再查一层映射。未出现的成员按默认值解释。
    """

    __tablename__: str = "chat_member_states"
    __table_args__: tuple[Any, ...] = (
        Index("ix_chat_member_states_room", "room_id"),
    )

    room_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    notify_level: Mapped[int | None] = mapped_column(Integer, nullable=True)
    break_until: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    nick: Mapped[str | None] = mapped_column(String(100), nullable=True)
    timeout_until: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class ChatRoomMls(Base):
    """房间的 MLS 开关；``encryption_mode=3`` 与桌面 SnChatRoom 语义一致。"""

    __tablename__: str = "chat_room_mls"

    room_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    encryption_mode: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3
    )
    mls_group_id: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class ChatCall(UUIDPrimaryKeyMixin, Base):
    """房间内的一次通话记录；媒体本身在 LiveKit，这里只存活动呼叫与发起人。"""

    __tablename__: str = "chat_calls"
    __table_args__: tuple[Any, ...] = (
        Index("ix_chat_calls_room", "room_id", "ended_at"),
    )

    room_id: Mapped[str] = mapped_column(String(64), nullable=False)
    call_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    started_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    ended_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class ChatMessagePin(UUIDPrimaryKeyMixin, Base):
    """房间置顶消息（服务端无置顶存储，由桌面在 pin 时上报快照）。

    ``message_json`` 保留上报的 ``SnChatMessage``，读取端免去再向房间拉取；
    同一房间按 ``message_id`` 幂等 upsert。
    """

    __tablename__: str = "chat_message_pins"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint(
            "room_id", "message_id", name="uq_chat_message_pins_slot"
        ),
        Index("ix_chat_message_pins_room", "room_id", "created_at"),
    )

    room_id: Mapped[str] = mapped_column(String(64), nullable=False)
    message_id: Mapped[str] = mapped_column(String(128), nullable=False)
    pinned_by: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    expires_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    message_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class ChatMessageIndex(UUIDPrimaryKeyMixin, Base):
    """聊天消息的服务端搜索索引（服务端无全文索引，由客户端同步时上报）。

    只存明文（E2EE 房间不上报）；``message_json`` 保留原始 SnChatMessage，命中后
    原样回给桌面解析，避免服务端重建消息形状。按账号隔离，跨账号不可见。
    """

    __tablename__: str = "chat_message_index"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint(
            "account_id",
            "room_id",
            "message_id",
            name="uq_chat_message_index_slot",
        ),
        Index("ix_chat_message_index_lookup", "account_id", "sent_at"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    room_id: Mapped[str] = mapped_column(String(64), nullable=False)
    message_id: Mapped[str] = mapped_column(String(128), nullable=False)
    sender_uid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sent_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    message_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    room_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class ChatRoom(Base):
    """Authoritative room; last_seq is allocated under a row lock."""

    __tablename__ = "chat_rooms"
    __table_args__ = (
        # 群号精确查询走这个唯一索引；名字与迁移保持一致。
        Index("uq_chat_rooms_room_number", "room_number", unique=True),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    type: Mapped[str] = mapped_column(String(16), nullable=False, default="group")
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    public: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    is_public: Mapped[bool] = mapped_column(nullable=False, default=False)
    last_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 群成员上限；入群与拉人都要在房间行锁内校验，防止并发超卖。
    max_members: Mapped[int] = mapped_column(
        Integer, nullable=False, default=DEFAULT_MAX_MEMBERS, server_default=sa.text(f"{DEFAULT_MAX_MEMBERS}")
    )
    # 群公告：群主与管理员可编辑，清空即撤下。单独成列而不是塞进 ``public``，
    # 是为了能随房间广播变更并保留「谁改的 / 什么时候改的」。
    announcement: Mapped[str | None] = mapped_column(Text, nullable=True)
    announcement_updated_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    announcement_author_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    # 全员禁言：打开后普通成员不能发言，群主与管理员不受影响。
    mute_all: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.text("false")
    )
    # 群号：短数字，只有群聊分配；私密房间一样有号，但不会出现在搜索结果里。
    room_number: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    deleted_at: Mapped[datetime.datetime | None] = mapped_column(UTCDateTime)


class ChatMember(Base):
    """Opaque chat account plus its authenticated LKM user identity."""

    __tablename__ = "chat_members"
    __table_args__ = (Index("ix_chat_members_user", "user_id", "room_id"),)

    room_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("chat_rooms.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="member")
    joined_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    left_at: Mapped[datetime.datetime | None] = mapped_column(UTCDateTime)


class ChatMessage(Base):
    """Messages and compound event rows share one ordered, durable sequence."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        UniqueConstraint("room_id", "seq", name="uq_chat_messages_room_seq"),
        UniqueConstraint(
            "room_id", "sender_id", "client_msg_id", name="uq_chat_messages_client"
        ),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    room_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("chat_rooms.id", ondelete="CASCADE"), nullable=False
    )
    sender_id: Mapped[str] = mapped_column(String(64), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False, default="message")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    client_msg_id: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    edited_at: Mapped[datetime.datetime | None] = mapped_column(UTCDateTime)
    deleted_at: Mapped[datetime.datetime | None] = mapped_column(UTCDateTime)
    recalled_by: Mapped[str | None] = mapped_column(String(64))


class ChatReadCursor(Base):
    __tablename__ = "chat_read_cursors"

    room_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("chat_rooms.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    read_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )




class ChatPushDelivery(Base):
    """Per-device delivery receipt, retained independently of the outbox worker."""

    __tablename__ = "chat_push_deliveries"
    message_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    device_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    sent_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
