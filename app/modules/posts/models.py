"""帖子域 ORM：帖子、反应/收藏/转发、合集、精选、分类与订阅。

desktop 的 SnPost 体系与 LKM 内容（内容/讨论）是两套独立数据：本模块自建
``posts`` 表族，不写 ``content_items``。作者只存 auth 侧的 ``account_id``（不建跨库
FK）；默认由作者个人账号署名，``organization_id`` 非空时改由所属组织署名。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    column,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import (
    Base,
    SoftDeleteMixin,
    UTCDateTime,
    UUIDPrimaryKeyMixin,
    now_iso,
)

#: 帖子类型（与 SnPost.type 一致）：0 帖子、1 文章。
POST_TYPE_POST = 0
POST_TYPE_ARTICLE = 1

#: 可见性（与 SnPost.visibility 一致）。
VISIBILITY_PUBLIC = 0

#: 订阅对象类型。
SUB_KIND_CATEGORY = "category"
SUB_KIND_TAG = "tag"
SUB_KIND_COLLECTION = "collection"


class Post(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    """一条帖子/文章；回复与转发也是 ``posts`` 行（用 *_post_id 指回父帖）。"""

    __tablename__: str = "posts"
    __table_args__: tuple[Any, ...] = (
        Index("ix_posts_organization_created", "organization_id", "created_at"),
        Index("ix_posts_replied", "replied_post_id"),
        Index("ix_posts_account_created", "account_id", "created_at"),
    )

    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("organizations.id"), nullable=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    #: 联合创作署名账号（UUID 字符串列表，不含主作者 account_id）。
    coauthor_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    description: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    slug: Mapped[str | None] = mapped_column(String(200), nullable=True)
    type: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    visibility: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    embed_view: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    attachments: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    tags: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    categories: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    #: 关联板块（content 域 ``boards.id``；可空 = 不关联）。
    board_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("boards.id"), nullable=True
    )
    #: 共创专栏（columns 域 ``columns.id``；可空 = 不挂专栏）。
    column_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("columns.id"), nullable=True
    )
    replied_post_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("posts.id"), nullable=True
    )
    threaded_post_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("posts.id"), nullable=True
    )
    forwarded_post_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("posts.id"), nullable=True
    )
    chained_post_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("posts.id"), nullable=True
    )
    pin_mode: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pinned_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    drafted_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    published_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    edited_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    views_unique: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    views_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class PostReaction(UUIDPrimaryKeyMixin, Base):
    """一条反应（同一账号对同一帖子同一符号只允许一次）。"""

    __tablename__: str = "post_reactions"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint(
            "post_id", "account_id", "symbol", name="uq_post_reactions_slot"
        ),
        Index("ix_post_reactions_post", "post_id"),
    )

    post_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("posts.id"), nullable=False
    )
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    attitude: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class PostBookmark(UUIDPrimaryKeyMixin, Base):
    """收藏：同一账号对同一帖子一行。"""

    __tablename__: str = "post_bookmarks"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("post_id", "account_id", name="uq_post_bookmarks_slot"),
        Index("ix_post_bookmarks_account", "account_id"),
    )

    post_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("posts.id"), nullable=False
    )
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class PostBoost(UUIDPrimaryKeyMixin, Base):
    """转发（boost）记录；与「转发帖」不同，boost 不产生新帖子。"""

    __tablename__: str = "post_boosts"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("post_id", "account_id", name="uq_post_boosts_slot"),
        Index("ix_post_boosts_post", "post_id"),
    )

    post_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("posts.id"), nullable=False
    )
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    boosted_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class PostCollection(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    """合集：归属个人账号或组织（二选一，按 slug 在归属方下唯一）。"""

    __tablename__: str = "post_collections"
    __table_args__: tuple[Any, ...] = (
        Index(
            "uq_post_collections_account_slug",
            "account_id",
            "slug",
            unique=True,
            postgresql_where=column("account_id").isnot(None),
        ),
        Index(
            "uq_post_collections_organization_slug",
            "organization_id",
            "slug",
            unique=True,
            postgresql_where=column("organization_id").isnot(None),
        ),
    )

    account_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("organizations.id"), nullable=True
    )
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    icon_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    background_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class PostCollectionItem(UUIDPrimaryKeyMixin, Base):
    """合集条目：``position`` 决定顺序（升序）。"""

    __tablename__: str = "post_collection_items"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint(
            "collection_id", "post_id", name="uq_post_collection_items_slot"
        ),
        Index("ix_post_collection_items_collection", "collection_id"),
    )

    collection_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("post_collections.id"), nullable=False
    )
    post_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("posts.id"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class PostFeatured(UUIDPrimaryKeyMixin, Base):
    """首页精选记录（每帖至多一条）。"""

    __tablename__: str = "post_featured"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("post_id", name="uq_post_featured_post"),
    )

    post_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("posts.id"), nullable=False
    )
    featured_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    social_credits: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class PostCategory(UUIDPrimaryKeyMixin, Base):
    """分类字典；帖子的 ``categories`` 存 slug 文本。"""

    __tablename__: str = "post_categories"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("slug", name="uq_post_categories_slug"),
    )

    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class PostSubscription(UUIDPrimaryKeyMixin, Base):
    """账号对分类/标签/合集的订阅（``kind`` + ``target_id`` 唯一）。"""

    __tablename__: str = "post_subscriptions"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint(
            "account_id", "kind", "target_id", name="uq_post_subscriptions_slot"
        ),
        Index("ix_post_subscriptions_account", "account_id"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class DiscoverySignal(UUIDPrimaryKeyMixin, Base):
    """探索画像信号：每个账号对某对象（publisher/账号/标签）的累计兴趣与屏蔽。

    一次 ``(account, kind, reference)`` 只有一行，重复反馈累加分数与互动次数。
    ``uninterested`` 为真表示已屏蔽，画像里作为 suppressed 返回。
    """

    __tablename__: str = "discovery_signals"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint(
            "account_id",
            "kind",
            "reference_id",
            name="uq_discovery_signals_slot",
        ),
        Index("ix_discovery_signals_account", "account_id"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    reference_id: Mapped[str] = mapped_column(String(100), nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    interaction_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_signal_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default=""
    )
    uninterested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class PostWatchPreference(Base):
    """账号按关注来源设置的事件开关；无记录时全部开启。"""

    __tablename__: str = "post_watch_preferences"

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    notify_reactions: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    notify_replies: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notify_chains: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notify_forwards: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notify_edits: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class PostEmbedding(Base):
    """Provider/model/content-specific embeddings; never reuse changed text vectors."""

    __tablename__: str = "post_embeddings"
    post_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("posts.id", ondelete="CASCADE"), primary_key=True
    )
    model_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    vector: Mapped[list[float]] = mapped_column(JSON, nullable=False)
