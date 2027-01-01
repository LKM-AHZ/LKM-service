"""帖子域入参（出参直接构造 dict，字段名与旧平台 ``SnPost`` 逐字兼容）。"""

from __future__ import annotations

import datetime

from pydantic import BaseModel, Field


class PostCreate(BaseModel):
    title: str | None = None
    description: str | None = None
    content: str | None = None
    language: str | None = None
    slug: str | None = None
    type: int = 0
    visibility: int = 0
    attachments: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    embeds: list[dict] = Field(default_factory=list)
    embed_view: dict | None = None
    thumbnail_id: str | None = None
    replied_post_id: str | None = None
    forwarded_post_id: str | None = None
    chained_post_id: str | None = None
    auto_chain: bool = True
    collection_ids: list[str] = Field(default_factory=list)
    coauthor_ids: list[str] = Field(default_factory=list)
    board_id: str | None = None
    column_id: str | None = None
    # 专栏参与模式：none=不参与；join_existing=主理人直接挂专栏；apply=投稿待审。
    # 传入 column_mode 时以它为准，column_id 仅在未传 mode 时兼容旧客户端。
    column_mode: str | None = None
    column_apply_id: str | None = None
    column_apply_note: str | None = None
    published_at: datetime.datetime | None = None
    drafted_at: datetime.datetime | None = None
    meta: dict | None = None


class PostUpdate(BaseModel):
    title: str | None = None
    description: str | None = None
    content: str | None = None
    language: str | None = None
    slug: str | None = None
    type: int | None = None
    visibility: int | None = None
    attachments: list[str] | None = None
    tags: list[str] | None = None
    categories: list[str] | None = None
    embeds: list[dict] | None = None
    embed_view: dict | None = None
    thumbnail_id: str | None = None
    collection_ids: list[str] | None = None
    coauthor_ids: list[str] | None = None
    board_id: str | None = None
    column_id: str | None = None
    # 专栏参与模式：none=不参与；join_existing=主理人直接挂专栏；apply=投稿待审。
    # 传入 column_mode 时以它为准，column_id 仅在未传 mode 时兼容旧客户端。
    column_mode: str | None = None
    column_apply_id: str | None = None
    column_apply_note: str | None = None
    published_at: datetime.datetime | None = None
    drafted_at: datetime.datetime | None = None
    meta: dict | None = None


class ReplyCreate(BaseModel):
    content: str
    title: str | None = None
    description: str | None = None
    attachments: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    auto_chain: bool = True


class ReactionCreate(BaseModel):
    type: str


class PinCreate(BaseModel):
    mode: int = 0


class CollectionCreate(BaseModel):
    slug: str
    name: str | None = None
    description: str | None = None
    icon_id: str | None = None
    background_id: str | None = None


class CollectionUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    icon_id: str | None = None
    background_id: str | None = None


class CollectionPostsAdd(BaseModel):
    post_ids: list[str]


class CollectionReorder(BaseModel):
    post_ids: list[str]


class BatchVisibility(BaseModel):
    post_ids: list[str]
    visibility: int
    published_at: datetime.datetime | None = None
    drafted_at: datetime.datetime | None = None


class BatchDelete(BaseModel):
    post_ids: list[str]


class WatchFilter(BaseModel):
    """单个 watch 来源的通知开关；缺省值与读端默认一致。"""

    reactions: bool = True
    replies: bool = True
    chains: bool = True
    forwards: bool = True
    edits: bool = True


class WatchUpdate(BaseModel):
    """``PUT /sphere/posts/watch``：按来源整组写入，key 与 SDK 的 wire 值一致。"""

    bookmark: WatchFilter | None = None
    reaction: WatchFilter | None = None
    reply: WatchFilter | None = None


class AutocompleteIn(BaseModel):
    content: str = Field(default="", max_length=100_000)


class CollectionPostAdd(BaseModel):
    """``POST .../collections/{slug}/posts``：单条追加；兼容旧客户端的批量字段。"""

    post_id: str | None = Field(default=None, min_length=1)
    post_ids: list[str] | None = None
    order: int | None = None


class DiscoveryFeedbackIn(BaseModel):
    kind: str = Field(min_length=1)
    reference_id: str = Field(min_length=1)
    feedback: str = Field(min_length=1)
    reason: str | None = None
    suppress: bool | None = None


class DiscoveryWeightIn(BaseModel):
    kind: str = Field(min_length=1)
    reference_id: str = Field(min_length=1)
    score_delta: float
    interaction_count: int = Field(default=1, ge=0)
    signal_type: str | None = None


class DiscoveryUninterestedIn(BaseModel):
    kind: str = Field(min_length=1)
    reference_id: str = Field(min_length=1)


class FeaturePostIn(BaseModel):
    featured: bool = True
