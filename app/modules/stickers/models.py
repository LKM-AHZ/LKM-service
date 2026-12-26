"""贴纸域 ORM：贴纸包、贴纸、账号拥有权。

图片保存在 files 域的库文件里，本表只存 ``image_id`` / ``icon_id``（不建跨域 FK）。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import (
    Base,
    SoftDeleteMixin,
    UTCDateTime,
    UUIDPrimaryKeyMixin,
    now_iso,
)


class StickerPack(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    """贴纸包；``prefix`` 是短码前缀（``:prefix+slug:``），全局唯一。"""

    __tablename__: str = "sticker_packs"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("prefix", name="uq_sticker_packs_prefix"),
        Index("ix_sticker_packs_organization", "organization_id"),
        Index("ix_sticker_packs_account", "account_id"),
    )

    account_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("organizations.id"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    icon_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class Sticker(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    """包内一张贴纸；``slug`` 在包内唯一。"""

    __tablename__: str = "stickers"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("pack_id", "slug", name="uq_stickers_pack_slug"),
        Index("ix_stickers_pack", "pack_id"),
    )

    pack_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("sticker_packs.id"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    image_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: 0 auto / 1 small / 2 medium / 3 large
    size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: 0 sticker / 1 emote
    mode: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class StickerOwn(UUIDPrimaryKeyMixin, Base):
    """账号把某个贴纸包加入自己的表情面板（``order`` 决定面板顺序）。"""

    __tablename__: str = "sticker_owns"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint(
            "account_id", "pack_id", name="uq_sticker_owns_slot"
        ),
        Index("ix_sticker_owns_account", "account_id"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    pack_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("sticker_packs.id"), nullable=False
    )
    order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )
