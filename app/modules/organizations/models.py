"""组织域 ORM：组织、成员/邀请、订阅、功能开关、验证域名、标签所有权。

个人不再需要发布者实体：内容默认归属个人账号；组织承载成员协作与署名。
成员与订阅都存 auth 侧的 ``account_id``（S5 拆库后只存逻辑 user_id，不建跨库 FK），
展示名/头像在出参时经 ``core.ports.snapshot`` 批量补齐。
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

#: 成员角色：100 所有者、50 管理者、0 普通成员。
ROLE_OWNER = 100
ROLE_MANAGER = 50
ROLE_MEMBER = 0

#: 订阅状态：0 待审批、1 已接受、2 已拒绝。
SUB_PENDING = 0
SUB_ACCEPTED = 1
SUB_REJECTED = 2


class Organization(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    """组织。``name`` 是全局唯一的 @handle，创建后不可改。"""

    __tablename__: str = "organizations"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("name", name="uq_organizations_name"),
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False)
    nick: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    bio: Mapped[str] = mapped_column(Text, nullable=False, default="")
    picture_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    background_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class OrganizationMember(UUIDPrimaryKeyMixin, Base):
    """组织成员。``joined_at`` 为空表示一条待处理邀请。"""

    __tablename__: str = "organization_members"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint(
            "organization_id", "account_id", name="uq_organization_members_account"
        ),
        Index("ix_organization_members_account", "account_id"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id"), nullable=False
    )
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    role: Mapped[int] = mapped_column(Integer, nullable=False, default=ROLE_MEMBER)
    joined_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    invited_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class OrganizationSubscription(UUIDPrimaryKeyMixin, Base):
    """账号对组织的订阅/关注申请；同一对 (organization, account) 只有一行。"""

    __tablename__: str = "organization_subscriptions"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint(
            "organization_id",
            "account_id",
            name="uq_organization_subscriptions_account",
        ),
        Index("ix_organization_subscriptions_account", "account_id"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id"), nullable=False
    )
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    state: Mapped[int] = mapped_column(
        Integer, nullable=False, default=SUB_ACCEPTED
    )
    notify: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_read_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    reviewed_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    reviewed_by_account_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, nullable=True
    )
    reject_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    ended_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class OrganizationFeature(Base):
    """组织布尔开关（``followRequiresApproval`` / ``postsRequireFollow``）。"""

    __tablename__: str = "organization_features"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id"), primary_key=True
    )
    flag: Mapped[str] = mapped_column(String(64), primary_key=True)


class OrganizationVerifiedDomain(UUIDPrimaryKeyMixin, Base):
    """组织验证域名：``/.well-known/dyson-domains.txt`` 含组织 handle 即通过。"""

    __tablename__: str = "organization_domains"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint(
            "organization_id", "domain", name="uq_organization_domains"
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id"), nullable=False
    )
    domain: Mapped[str] = mapped_column(String(253), nullable=False)
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    verified_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    last_checked_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    failed_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class PostTag(UUIDPrimaryKeyMixin, Base):
    """帖子标签注册表：归属组织与保护位。

    内容条目上的标签仍是 ``content_items.tags`` / ``posts.tags`` 里的自由文本；本表
    只承载创作者中心使用的「标签所有权 / 保护 / 事件」元数据，故与具体帖子不建 FK。
    """

    __tablename__: str = "post_tags"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("slug", name="uq_post_tags_slug"),
    )

    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    owner_organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("organizations.id"), nullable=True
    )
    is_protected: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    is_event: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    event_ends_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )
