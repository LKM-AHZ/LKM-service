"""发布者域 REST 出参（``/sphere/organizations`` 兼容面，裸 JSON 无 ApiResp 信封）。

desktop 直接以 ``SnPublisher`` / ``SnPublisherMember`` / ``SnPublisherSubscriber`` /
``SnPostTag`` 等模型解析这些响应，字段名与嵌套形状必须逐字兼容；账号子结构沿用
``/stargate`` 好友兼容面的最小 ``SnAccount`` 子集。
"""

from __future__ import annotations

import datetime

from pydantic import BaseModel, Field


class FileRefOut(BaseModel):
    """``SnCloudFileReference`` 的最小兼容形状；desktop 用 ``id`` 走 LKM 文件预览。"""

    id: str
    name: str = ""
    mime_type: str | None = None
    url: str | None = None


class AccountProfileOut(BaseModel):
    """``SnAccountProfile`` 的最小兼容形状（必填字段齐全）。"""

    id: str
    first_name: str = ""
    middle_name: str = ""
    last_name: str = ""
    bio: str = ""
    gender: str = ""
    pronouns: str = ""
    location: str = ""
    time_zone: str = ""
    birthday: datetime.datetime | None = None
    links: list[dict] = Field(default_factory=list)
    last_seen_at: datetime.datetime | None = None
    active_badge: dict | None = None
    experience: int = 0
    level: int = 0
    social_credits: float = 100
    social_credits_level: int = 0
    leveling_progress: float = 0
    picture: dict | None = None
    background: dict | None = None
    verification: dict | None = None
    username_color: dict | None = None
    created_at: datetime.datetime
    updated_at: datetime.datetime
    deleted_at: datetime.datetime | None = None


class AccountOut(BaseModel):
    """``SnAccount`` 的最小兼容形状（desktop 解析要求必填字段均在）。"""

    id: str
    name: str
    nick: str
    language: str = "zh_CN"
    region: str = ""
    is_superuser: bool = False
    automated_id: str | None = None
    profile: AccountProfileOut
    perk_subscription: dict | None = None
    badges: list[dict] = Field(default_factory=list)
    contacts: list[dict] = Field(default_factory=list)
    activated_at: datetime.datetime | None = None
    created_at: datetime.datetime
    updated_at: datetime.datetime
    deleted_at: datetime.datetime | None = None


class OrganizationOut(BaseModel):
    id: str
    type: int = 1
    name: str
    nick: str
    bio: str = ""
    picture: FileRefOut | None = None
    background: FileRefOut | None = None
    account_id: str | None = None
    account: AccountOut | None = None
    created_at: datetime.datetime
    updated_at: datetime.datetime
    deleted_at: datetime.datetime | None = None


class MemberOut(BaseModel):
    publisher_id: str
    publisher: OrganizationOut | None = None
    account_id: str
    account: AccountOut | None = None
    role: int
    joined_at: datetime.datetime | None = None
    created_at: datetime.datetime
    updated_at: datetime.datetime
    deleted_at: datetime.datetime | None = None


class SubscriptionOut(BaseModel):
    id: str
    account_id: str | None = None
    publisher_id: str
    publisher: OrganizationOut | None = None
    state: int = 1
    notify: bool = True
    last_read_at: datetime.datetime | None = None
    reviewed_at: datetime.datetime | None = None
    reviewed_by_account_id: str | None = None
    reject_reason: str | None = None
    ended_at: datetime.datetime | None = None
    is_pending: bool = False
    is_active: bool = True
    account: AccountOut | None = None
    created_at: datetime.datetime
    updated_at: datetime.datetime
    deleted_at: datetime.datetime | None = None


class SubscriptionStatusOut(BaseModel):
    subscription: SubscriptionOut | None = None
    follow_request: SubscriptionOut | None = None
    requires_approval: bool = False
    status: str = "none"
    message: str = ""
    is_pending: bool = False
    is_active: bool = False
    notify: bool = True


class SubscriberOut(BaseModel):
    subscription: SubscriptionOut
    account: AccountOut | None = None


class SubscriptionWithStatusOut(BaseModel):
    subscription: SubscriptionOut
    is_live: bool = False
    latest_content_at: datetime.datetime | None = None
    has_new_content: bool = False


class StatsOut(BaseModel):
    posts_created: int = 0
    sticker_packs_created: int = 0
    stickers_created: int = 0
    upvote_received: int = 0
    downvote_received: int = 0


class HeatmapItemOut(BaseModel):
    date: datetime.date
    count: int


class HeatmapOut(BaseModel):
    unit: str = "day"
    period_start: datetime.datetime
    period_end: datetime.datetime
    items: list[HeatmapItemOut] = Field(default_factory=list)


class RatingOverviewOut(BaseModel):
    rating: float
    rank: int
    total_publishers: int
    percentile: float
    grade: str


class LeaderboardEntryOut(BaseModel):
    publisher_id: str
    name: str
    nick: str
    picture: FileRefOut | None = None
    rating: float
    rank: int
    percentile: float
    grade: str


class QuotaOut(BaseModel):
    total: int
    used: int
    remaining: int
    level: int = 0
    perk_level: int = 0
    records: list[dict] = Field(default_factory=list)


class VerifiedDomainOut(BaseModel):
    id: str
    publisher_id: str
    domain: str
    status: int = 0
    verified_at: datetime.datetime | None = None
    last_checked_at: datetime.datetime | None = None
    failed_attempts: int = 0
    last_error: str | None = None
    created_at: datetime.datetime
    updated_at: datetime.datetime


class TagOut(BaseModel):
    id: str
    slug: str
    name: str | None = None
    description: str | None = None
    owner_publisher_id: str | None = None
    owner_publisher: OrganizationOut | None = None
    is_protected: bool = False
    is_event: bool = False
    event_ends_at: datetime.datetime | None = None
    created_at: datetime.datetime
    updated_at: datetime.datetime
    posts: list[dict] = Field(default_factory=list)
    usage: int = 0


class TagRecordOut(BaseModel):
    id: str
    slug: str
    name: str | None = None
    description: str | None = None
    is_protected: bool = False
    is_event: bool = False
    event_ends_at: datetime.datetime | None = None


class TagQuotaOut(BaseModel):
    total: int
    used: int
    remaining: int
    level: int = 0
    perk_level: int = 0
    records: list[TagRecordOut] = Field(default_factory=list)


# ── 请求体 ────────────────────────────────────────────────────────────


class OrganizationCreate(BaseModel):
    name: str = Field(min_length=2, max_length=32)
    nick: str = ""
    bio: str = ""
    picture_id: str | None = None
    background_id: str | None = None


class OrganizationUpdate(BaseModel):
    nick: str | None = None
    bio: str | None = None
    picture_id: str | None = None
    background_id: str | None = None


class InviteCreate(BaseModel):
    related_user_id: str
    role: int = 0


class FeatureToggle(BaseModel):
    flag: str


class DomainCreate(BaseModel):
    domain: str = Field(min_length=1, max_length=253)


class NotifyUpdate(BaseModel):
    notify: bool


class RejectFollowRequest(BaseModel):
    reason: str | None = None


class TagCreate(BaseModel):
    slug: str = Field(min_length=1, max_length=100)
    name: str | None = None
    description: str | None = None


class TagUpdate(BaseModel):
    name: str | None = None
    description: str | None = None


class TagProtectionUpdate(BaseModel):
    is_protected: bool
