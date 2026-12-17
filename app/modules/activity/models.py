"""活动域 ORM：在线会话、播放记录、目录、收藏/作品状态、评价、Bangumi 连接。

桌面把 wire 形状冻结在 ``lib/activity/pulsar_models.dart``（手写 fromJson），本模块按
同一键名读写。``account_id`` 一律裸 uuid（auth 域权威），``catalog_id`` 存字符串（桌面
可能传来自建或外部目录的标识）。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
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

from app.db.base import (
    Base,
    UTCDateTime,
    UUIDPrimaryKeyMixin,
    now_iso,
)


def _created() -> datetime.datetime:
    return now_iso()


class ActivityCatalogItem(UUIDPrimaryKeyMixin, Base):
    """可被收藏/评价/播放记录引用的目录条目，含本地记录和授权同步的远端作品摘要。"""

    __tablename__: str = "activity_catalog_items"
    __table_args__: tuple[Any, ...] = (
        Index("ix_activity_catalog_domain", "domain"),
        Index("ix_activity_catalog_provider", "provider", "provider_key"),
    )

    domain: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    slug: Mapped[str | None] = mapped_column(String(200), nullable=True)
    urn: Mapped[str | None] = mapped_column(String(300), nullable=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    provider_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    subtitle: Mapped[str | None] = mapped_column(String(300), nullable=True)
    caption: Mapped[str | None] = mapped_column(String(300), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    artwork_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    banner_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    duration_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    release_date: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class ActivitySession(UUIDPrimaryKeyMixin, Base):
    """一条「正在播放」会话；同一 ``manual_id`` 重发即续租（租约到点不再返回）。"""

    __tablename__: str = "activity_sessions"
    __table_args__: tuple[Any, ...] = (
        Index("ix_activity_sessions_account", "account_id", "lease_expires_at"),
        Index("ix_activity_sessions_manual", "account_id", "manual_id"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    domain: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    manual_id: Mapped[str] = mapped_column(
        String(128), nullable=False, default="default"
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    subtitle: Mapped[str | None] = mapped_column(String(300), nullable=True)
    caption: Mapped[str | None] = mapped_column(String(300), nullable=True)
    artwork_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    large_image: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    small_image: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    lease_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5
    )
    lease_expires_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False
    )
    visibility: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    started_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    ended_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    catalog_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class ActivityScrobble(UUIDPrimaryKeyMixin, Base):
    """播放记录（Scrobble）。"""

    __tablename__: str = "activity_scrobbles"
    __table_args__: tuple[Any, ...] = (
        Index("ix_activity_scrobbles_account", "account_id", "played_at"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    catalog_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    domain: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    client_name: Mapped[str] = mapped_column(
        String(100), nullable=False, default=""
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    subtitle: Mapped[str | None] = mapped_column(String(300), nullable=True)
    caption: Mapped[str | None] = mapped_column(String(300), nullable=True)
    artwork_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    listened_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    duration_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    played_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )


class ActivityCollection(UUIDPrimaryKeyMixin, Base):
    """收藏夹/清单。``kind='favorites'`` 每个 ``(account, domain)`` 至多一条，按需创建。"""

    __tablename__: str = "activity_collections"
    __table_args__: tuple[Any, ...] = (
        Index("ix_activity_collections_account", "account_id", "domain"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    domain: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    kind: Mapped[str] = mapped_column(
        String(32), nullable=False, default="watchlist"
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_public: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    artwork_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class ActivityCollectionItem(UUIDPrimaryKeyMixin, Base):
    """清单条目。``catalog_id`` 为空时用自带 ``title/subtitle/artwork_url`` 合成展示项。"""

    __tablename__: str = "activity_collection_items"
    __table_args__: tuple[Any, ...] = (
        Index("ix_activity_collection_items_collection", "collection_id"),
    )

    collection_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("activity_collections.id", ondelete="CASCADE"),
        nullable=False,
    )
    catalog_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    subtitle: Mapped[str | None] = mapped_column(String(300), nullable=True)
    artwork_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    progress: Mapped[int | None] = mapped_column(Integer, nullable=True)
    volume_progress: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class ActivityReview(UUIDPrimaryKeyMixin, Base):
    """用户对一条目录条目的评分/短评。"""

    __tablename__: str = "activity_reviews"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint(
            "account_id", "catalog_id", name="uq_activity_reviews_account_catalog"
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    catalog_id: Mapped[str] = mapped_column(String(64), nullable=False)
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class ActivityBangumiConnection(Base):
    """Bangumi 账号连接、加密令牌及三方合并基线。"""

    __tablename__: str = "activity_bangumi_connections"

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    access_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    sync_state: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    provider: Mapped[str] = mapped_column(
        String(32), nullable=False, default="bangumi"
    )
    linked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sync_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    conflict_policy: Mapped[str] = mapped_column(
        String(32), nullable=False, default="remote"
    )
    remote_user_id: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    remote_username: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    nickname: Mapped[str | None] = mapped_column(String(100), nullable=True)
    avatar_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    last_synced_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    linked_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )
