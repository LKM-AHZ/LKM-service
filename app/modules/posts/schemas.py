"""帖子域入参（出参直接构造 dict，字段名与 Solar ``SnPost`` 逐字兼容）。"""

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


class WatchUpdate(BaseModel):
    bookmarks: dict[str, bool] | None = None
    reactions: dict[str, bool] | None = None
    replies: dict[str, bool] | None = None
