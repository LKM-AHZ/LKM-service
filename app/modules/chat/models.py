"""聊天域模型：邀请审批记录。

聊天消息与房间真身在 Tinode；LKM 只存「邀请人 → 被邀请人 / 房间」的待办记录。
``inviter_id``/``invitee_id`` 是 auth 库用户的裸 UUID（业务库不做物理外键）。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import Index, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from core.db.base import Base, UTCDateTime, UUIDPrimaryKeyMixin, now_iso


class ChatInvite(UUIDPrimaryKeyMixin, Base):
    """一条聊天室邀请；接受后由被邀请人的客户端自行 subscribe 对应 Tinode topic。"""

    __tablename__: str = "chat_invites"
    __table_args__: tuple[Any, ...] = (
        Index("ix_chat_invites_invitee_status", "invitee_id", "status"),
        Index("ix_chat_invites_room_invitee", "room_id", "invitee_id"),
    )

    room_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # 房间展示名由邀请方客户端带上：LKM 不是 Tinode 房主，未订阅时无法 describe。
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
