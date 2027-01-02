"""search 读响应的 msgspec Struct 镜像（B6c，roadmap §6.5.2 扩面）。

search 是**命中列表**端点（多字段 × N 条），与 timeline 同属 msgspec 收益面：Pydantic
``PageData[SearchHit]`` 仍负责构造/校验，本模块只做「校验后 → 可 msgspec 直编」的镜像。

字段名与 Pydantic 逐一对齐且保持 **snake_case**（与 ``feed/wire.py`` 同理：不按蓝图 §6.5.2
字面用 ``to_camel``，既有前端契约消费 snake_case）。

编码等价性（datetime/UUID/None）由 ``tests/test_read_msgspec.py`` 的参数化用例守。
"""

from __future__ import annotations

import datetime
import uuid

import msgspec

from app.common import PageData
from app.modules.search.schemas import (
    ActivePerson,
    SearchCounts,
    SearchHit,
    SearchSuggestion,
    TagStats,
)


class SearchHitWire(msgspec.Struct):
    """``SearchHit`` 的 msgspec 镜像（字段同序同名）。"""

    id: uuid.UUID
    content_type: str
    board_id: uuid.UUID | None
    title: str
    excerpt: str
    slug: str | None
    author_id: uuid.UUID | None
    author_name: str
    like_count: int
    comment_count: int
    view_count: int
    published_at: datetime.datetime | None
    created_at: datetime.datetime
    document_code: str | None
    version: int | None
    project_id: uuid.UUID | None
    # 目录型命中的展示字段（与 Pydantic 同名同默认，两条序列化路径 JSON 等价）。
    description: str = ""
    tags: list[str] = []
    progress: int | None = None
    article_count: int | None = None
    follower_count: int | None = None


class SearchPageWire(msgspec.Struct):
    """``PageData[SearchHit]`` 的 msgspec 镜像。"""

    items: list[SearchHitWire]
    total: int
    page: int
    pages: int


class SearchCountsWire(msgspec.Struct):
    """``SearchCounts`` 的 msgspec 镜像。"""

    content: int
    content_by_type: dict[str, int]
    library_file: int
    board: int
    project: int
    column: int


class TagCountWire(msgspec.Struct):
    tag: str
    count: int


class TagStatsWire(msgspec.Struct):
    tag: str
    content_count: int
    related_tags: list[TagCountWire]


class ActivePersonWire(msgspec.Struct):
    account_id: uuid.UUID
    name: str
    content_count: int
    engagement: int


class SearchSuggestionWire(msgspec.Struct):
    kind: str
    text: str
    hint: str = ""
    content_id: uuid.UUID | None = None


def hit_to_wire(hit: SearchHit) -> SearchHitWire:
    """单个命中项 → msgspec 镜像；显式取字段，避免 ``model_dump`` 开销。"""
    return SearchHitWire(
        id=hit.id,
        content_type=hit.content_type,
        board_id=hit.board_id,
        title=hit.title,
        excerpt=hit.excerpt,
        slug=hit.slug,
        author_id=hit.author_id,
        author_name=hit.author_name,
        like_count=hit.like_count,
        comment_count=hit.comment_count,
        view_count=hit.view_count,
        published_at=hit.published_at,
        created_at=hit.created_at,
        document_code=hit.document_code,
        version=hit.version,
        project_id=hit.project_id,
        description=hit.description,
        tags=hit.tags,
        progress=hit.progress,
        article_count=hit.article_count,
        follower_count=hit.follower_count,
    )


def to_wire(page: PageData[SearchHit]) -> SearchPageWire:
    """Pydantic 分页（已校验）→ msgspec 镜像。"""
    return SearchPageWire(
        items=[hit_to_wire(hit) for hit in page.items],
        total=page.total,
        page=page.page,
        pages=page.pages,
    )


def hits_to_wire(items: list[SearchHit]) -> list[SearchHitWire]:
    """榜单形命中列表（不分页）→ msgspec 镜像。"""
    return [hit_to_wire(hit) for hit in items]


def counts_to_wire(counts: SearchCounts) -> SearchCountsWire:
    return SearchCountsWire(
        content=counts.content,
        content_by_type=counts.content_by_type,
        library_file=counts.library_file,
        board=counts.board,
        project=counts.project,
        column=counts.column,
    )


def tag_stats_to_wire(stats: TagStats) -> TagStatsWire:
    return TagStatsWire(
        tag=stats.tag,
        content_count=stats.content_count,
        related_tags=[
            TagCountWire(tag=t.tag, count=t.count) for t in stats.related_tags
        ],
    )


def people_to_wire(items: list[ActivePerson]) -> list[ActivePersonWire]:
    return [
        ActivePersonWire(
            account_id=p.account_id,
            name=p.name,
            content_count=p.content_count,
            engagement=p.engagement,
        )
        for p in items
    ]


def suggestions_to_wire(
    items: list[SearchSuggestion],
) -> list[SearchSuggestionWire]:
    return [
        SearchSuggestionWire(
            kind=s.kind, text=s.text, hint=s.hint, content_id=s.content_id
        )
        for s in items
    ]
