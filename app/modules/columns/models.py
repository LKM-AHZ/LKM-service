"""专栏（columns）域 ORM 模型：专栏与专栏申请。

步骤 9 切片 3 自 ``content.models`` 迁出，**表名、列、索引一字不变**；``content_items.column_id``
仍是指向本模块 ``columns.id`` 的字符串外键，content 侧不 import 本模块的类。

连载已收敛进 ``content_items``（``content_type='column_post'``，见原迁移
``0010_column_posts_convergence``（已压平折入基线 ``0001_initial``））：本模块不再持有连载 ORM，读写一律经
``app.ports.content`` 端口。``ColumnPostStatus`` 保留为对外 DTO 的兼容状态枚举。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    column,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import (  # 注意是 db.base 不是 db.models
    Base,
    UTCDateTime,
    UUIDPrimaryKeyMixin,
    now_iso,
)
from app.modules.columns.column_models import (
    ColumnApplicationStatus,
    ColumnStatus,
)


class ColumnApplication(UUIDPrimaryKeyMixin, Base):
    __tablename__: str = "column_applications"
    __table_args__ = (
        # 同一用户同时只能有一条待审专栏申请；被拒/已通过的行不占用该槽位
        # （冷却期由 service 层按 reviewed_at 判）。
        Index(
            "uq_column_applications_pending_user",
            "user_id",
            unique=True,
            postgresql_where=column("status") == "pending",
        ),
        Index("ix_column_applications_user_status", "user_id", "status"),
    )

    # S5 拆库后 user FK 断为逻辑 user_id（auth 独立库权威，此处不再物理外键）
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(String(300), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[ColumnApplicationStatus] = mapped_column(
        String(20), nullable=False, default=ColumnApplicationStatus.PENDING
    )
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    reviewed_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    column: Mapped[Column | None] = relationship(
        back_populates="application", uselist=False
    )


class Column(UUIDPrimaryKeyMixin, Base):
    __tablename__: str = "columns"

    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, nullable=False
    )  # S5: auth user_id 逻辑引用
    application_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("column_applications.id"), unique=True, nullable=True
    )
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(String(300), nullable=False)
    slug: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    cover_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    author_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    author_title: Mapped[str | None] = mapped_column(String(80), nullable=True)
    author_bio: Mapped[str | None] = mapped_column(Text, nullable=True)
    avatar_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    follower_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    like_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    subscribe_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    article_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tags: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    badges: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    board_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("boards.id"), nullable=True
    )
    status: Mapped[ColumnStatus] = mapped_column(
        String(20), nullable=False, default=ColumnStatus.ACTIVE
    )
    # 资源级功能开关：``{feature_key: bool}``。
    features: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )

    application: Mapped[ColumnApplication | None] = relationship(
        back_populates="column"
    )


class ColumnPostApplication(UUIDPrimaryKeyMixin, Base):
    """文章投稿申请：作者把帖子投给共创专栏，由专栏主理人审核。

    ``join_existing`` 不落这张表（主理人本人直接挂 ``posts.column_id``）；
    只有 ``apply`` 流程在这里排队。通过审核时由 service 把帖子挂上专栏。
    """

    __tablename__: str = "column_post_applications"
    __table_args__ = (
        # 同一帖子同时只能有一条待审投稿；被拒/已通过后可再次提交
        Index(
            "uq_column_post_applications_pending_post",
            "post_id",
            unique=True,
            postgresql_where=column("status") == "pending",
        ),
        Index("ix_column_post_applications_column_status", "column_id", "status"),
        Index("ix_column_post_applications_account_status", "account_id", "status"),
    )

    column_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("columns.id"), nullable=False
    )
    post_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("posts.id"), nullable=False)
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, nullable=False
    )  # S5: auth user_id 逻辑引用
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[ColumnApplicationStatus] = mapped_column(
        String(20), nullable=False, default=ColumnApplicationStatus.PENDING
    )
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    reviewed_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
