from __future__ import annotations

import datetime
import uuid
from enum import StrEnum
from typing import Any

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import (
    Base,
    SoftDeleteMixin,
    UTCDateTime,
    UUIDPrimaryKeyMixin,
    now_iso,
)


class BlogSeriesStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


BLOG_TABLE_PLAN = {
    "blog_series": [
        "id",
        "owner_id",
        "title",
        "description",
        "cover_url",
        "slug",
        "status",
        "created_at",
        "updated_at",
    ],
    "blog_stars": [
        "user_id",
        "series_id",
        "created_at",
    ],
    "blog_comments": [
        "id",
        "user_id",
        "series_id",
        "content",
        "parent_id",
        "created_at",
        "updated_at",
        # BlogComment 带 SoftDeleteMixin：漏掉 deleted_at 会让这份表结构说明与实际模型不符
        "deleted_at",
    ],
    "blog_content": [
        "id",
        "series_id",
        "path",
        "content",
        "sha3",
        "version",
        "created_at",
        "updated_at",
    ],
    "blog_content_revisions": [
        "content_id",
        "version",
        "content",
        "sha3",
        "author_id",
        "message",
        "created_at",
    ],
}


class BlogSeries(UUIDPrimaryKeyMixin, Base):
    __tablename__: str = "blog_series"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_blog_series_slug"),
        # `slug` 由旧 `repo_name` 列重命名而来，create_all 的加性补列不得静默绕过
        # 显式迁移；原增量 `0007_blog_postgres` 已压平折入基线 `0001_initial`。
        {"info": {"required_migration_columns": {"slug": "0001_initial"}}},
    )

    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, nullable=False
    )  # S5: auth user_id
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    cover_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[BlogSeriesStatus] = mapped_column(
        String(20), nullable=False, default=BlogSeriesStatus.ACTIVE
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )

    comments: Mapped[list[BlogComment]] = relationship(
        back_populates="series", cascade="all, delete-orphan"
    )
    stars: Mapped[list[BlogStar]] = relationship(
        back_populates="series", cascade="all, delete-orphan"
    )
    contents: Mapped[list[BlogContent]] = relationship(
        back_populates="series", cascade="all, delete-orphan"
    )


class BlogStar(Base):
    __tablename__: str = "blog_stars"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True
    )  # S5: auth user_id
    series_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("blog_series.id"), primary_key=True, index=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )

    series: Mapped[BlogSeries] = relationship(back_populates="stars")


class BlogComment(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    """博客系列评论。软删（批 4）：``deleted_at`` 非空即已删，列表与计数统一过滤。"""

    __tablename__: str = "blog_comments"

    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)  # S5: auth user_id
    series_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("blog_series.id"), nullable=False, index=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("blog_comments.id"), nullable=True, index=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )

    series: Mapped[BlogSeries] = relationship(back_populates="comments")
    # remote_side 用字符串：主键 id 来自 UUIDPrimaryKeyMixin，类体内无 `id` 名字绑定
    # （写 [id] 会解析到内置函数 id，configure_mappers 直接报错）
    parent: Mapped[BlogComment | None] = relationship(
        remote_side="BlogComment.id", back_populates="replies"
    )
    replies: Mapped[list[BlogComment]] = relationship(
        back_populates="parent", cascade="all, delete-orphan"
    )


class BlogContent(UUIDPrimaryKeyMixin, Base):
    """PostgreSQL 中的当前正文；每个系列路径只有一条当前记录。"""

    __tablename__: str = "blog_content"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("series_id", "path", name="uq_blog_content_series_path"),
    )

    series_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("blog_series.id"), nullable=False, index=True
    )
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    sha3: Mapped[str | None] = mapped_column(String(128), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )

    series: Mapped[BlogSeries] = relationship()


class BlogContentRevision(Base):
    """追加式正文历史；恢复旧版本也会写入新的版本号。"""

    __tablename__: str = "blog_content_revisions"

    content_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("blog_content.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    sha3: Mapped[str | None] = mapped_column(String(128), nullable=True)
    author_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    message: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
