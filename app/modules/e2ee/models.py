"""E2EE / MLS 控制面 ORM：设备、KeyPackage 池、群组元数据、信封建箱、reshare。

服务端**不持有**群密钥、ratchet 状态或明文；``ciphertext``/``group_info`` 只是待转发的
不透明字节。``group_id`` 是客户端生成的字符串（聊天房通常为 ``room:<room_id>``）。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import (
    Base,
    UTCDateTime,
    UUIDPrimaryKeyMixin,
    now_iso,
)


def _created() -> datetime.datetime:
    return now_iso()


class E2eeDevice(UUIDPrimaryKeyMixin, Base):
    """账号下的一台 MLS 设备（首次上传 KeyPackage 时隐式注册）。"""

    __tablename__: str = "e2ee_devices"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint(
            "account_id", "device_id", name="uq_e2ee_devices_account_device"
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    device_id: Mapped[str] = mapped_column(String(128), nullable=False)
    revoked_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class E2eeKeyPackage(UUIDPrimaryKeyMixin, Base):
    """一次性 KeyPackage；被拉取即标记 ``consumed_at``，不再下发。"""

    __tablename__: str = "e2ee_key_packages"
    __table_args__: tuple[Any, ...] = (
        Index(
            "ix_e2ee_key_packages_device",
            "account_id",
            "device_id",
            "consumed_at",
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    device_id: Mapped[str] = mapped_column(String(128), nullable=False)
    key_package: Mapped[str] = mapped_column(Text, nullable=False)
    consumed_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )


class E2eeGroup(UUIDPrimaryKeyMixin, Base):
    """群组控制面元数据（所有权、epoch、公开发布的 GroupInfo）。"""

    __tablename__: str = "e2ee_groups"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("group_id", name="uq_e2ee_groups_group_id"),
    )

    group_id: Mapped[str] = mapped_column(String(200), nullable=False)
    chat_room_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bootstrap_device_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True
    )
    epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    state_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1
    )
    group_info: Mapped[str | None] = mapped_column(Text, nullable=True)
    ratchet_tree: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class E2eeGroupDevice(Base):
    """已加入某群组的设备（commit 扇出的收件人集合）。"""

    __tablename__: str = "e2ee_group_devices"
    __table_args__: tuple[Any, ...] = (
        Index("ix_e2ee_group_devices_account", "account_id"),
    )

    group_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    device_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )


class E2eeEnvelope(UUIDPrimaryKeyMixin, Base):
    """MLS 应用消息及 Welcome/Commit/Proposal 的设备信箱；每行只属于一台目标设备。"""

    __tablename__: str = "e2ee_envelopes"
    __table_args__: tuple[Any, ...] = (
        Index(
            "ix_e2ee_envelopes_pending",
            "recipient_device_id",
            "acked_at",
        ),
    )

    group_id: Mapped[str] = mapped_column(String(200), nullable=False)
    recipient_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, nullable=False
    )
    recipient_device_id: Mapped[str] = mapped_column(
        String(128), nullable=False
    )
    type: Mapped[int] = mapped_column(Integer, nullable=False)
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    header: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    client_message_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True
    )
    acked_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )


class E2eeReshareRequired(Base):
    """「该设备的 GroupInfo 已过期，请重新加入」标记。"""

    __tablename__: str = "e2ee_reshare_required"

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    group_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    reason: Mapped[str | None] = mapped_column(String(100), nullable=True)
    epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
