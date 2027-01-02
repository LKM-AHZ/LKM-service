"""content 域的检索投影：索引文档、FTS 查询分支。

search 模块不再读 ``content.models``：文档形状与可见性口径（已发布、未软删）由 content
自己给出，search 只负责跨域合并、排序与引擎交互。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any, cast

from sqlalchemy import case, func, literal, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from app.common import parse_tags
from app.contracts.search import IndexDoc
from app.modules.content.models import Board, ContentItem, ContentStatus
from app.ports.snapshot import get_user_display_names, get_user_snapshot_batch

#: ILIKE 子串匹配的转义字符（与 search 侧一致）。
_LIKE_ESCAPE = "\\"


def _like_pattern(term: str) -> str:
    escaped = (
        term.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("%", f"{_LIKE_ESCAPE}%")
        .replace("_", f"{_LIKE_ESCAPE}_")
    )
    return f"%{escaped}%"


def _tag_list(raw: str | None) -> list[str]:
    return parse_tags(raw) if raw else []


def build_doc(item: ContentItem, author_name: str = "") -> IndexDoc:
    """把一条 ``content_items`` 行映射成索引文档（可选字段缺失时不落 key）。"""
    doc: dict[str, Any] = {
        "id": str(item.id),
        "content_type": item.content_type,
        "board_id": str(item.board_id),
        "title": item.title or "",
        "excerpt": item.excerpt or "",
        "content": item.content or "",
        "tags": _tag_list(item.tags),
        "author_id": str(item.author_id) if item.author_id else "",
        "author_name": author_name,
    }
    if item.summary:
        doc["summary"] = item.summary
    if item.keywords:
        doc["keywords"] = _tag_list(item.keywords)
    if item.published_at is not None:
        doc["published_at"] = item.published_at.isoformat()
    if item.created_at is not None:
        doc["created_at"] = item.created_at.isoformat()
    return doc


def _match(term: str, content_type: str | None) -> tuple[Any, list[Any]]:
    """``(tsquery, 谓词)``：tsvector 命中或 ILIKE 子串命中，可叠加内容类型过滤。"""
    query = func.websearch_to_tsquery("simple", term)
    fts = ContentItem.search_vector.bool_op("@@")(query)
    pattern = _like_pattern(term)
    contains = or_(
        ContentItem.title.ilike(pattern, escape=_LIKE_ESCAPE),
        ContentItem.excerpt.ilike(pattern, escape=_LIKE_ESCAPE),
        ContentItem.content.ilike(pattern, escape=_LIKE_ESCAPE),
        ContentItem.summary.ilike(pattern, escape=_LIKE_ESCAPE),
        ContentItem.keywords.ilike(pattern, escape=_LIKE_ESCAPE),
        ContentItem.tags.ilike(pattern, escape=_LIKE_ESCAPE),
    )
    conditions: list[Any] = [
        ContentItem.status == ContentStatus.PUBLISHED,
        or_(fts, contains),
    ]
    if content_type:
        conditions.append(ContentItem.content_type == content_type)
    return query, conditions


def search_select(
    term: str, content_type: str | None
) -> Select[uuid.UUID, str, Any, datetime.datetime]:
    """内容侧的检索分支：``(id, source, rank, created_at)``，供 search 做 UNION。"""
    query, conditions = _match(term, content_type)
    return select(
        ContentItem.id.label("id"),
        literal("content").label("source"),
        func.ts_rank(ContentItem.search_vector, query).label("rank"),
        ContentItem.created_at.label("created_at"),
    ).where(*cast(Any, conditions))


async def count_matching(
    db: AsyncSession, *, term: str, content_type: str | None = None
) -> int:
    _, conditions = _match(term, content_type)
    return int(
        await db.scalar(
            select(func.count())
            .select_from(ContentItem)
            .where(*cast(Any, conditions), ContentItem.deleted_at.is_(None))
        )
        or 0
    )


async def _display_name(db: AsyncSession, author_id: uuid.UUID | None) -> str:
    if author_id is None:
        return ""
    snaps = await get_user_snapshot_batch(db, user_ids=[author_id])
    snap = snaps.get(author_id)
    return snap.display_name if snap else ""


async def index_doc(db: AsyncSession, item_id: uuid.UUID) -> IndexDoc | None:
    """可索引则返回文档，否则 ``None``（已软删 / 未发布）。"""
    item = await db.get(ContentItem, item_id)
    if (
        item is None
        or item.deleted_at is not None
        or item.status != ContentStatus.PUBLISHED
    ):
        return None
    return build_doc(item, await _display_name(db, item.author_id))


async def index_docs_batch(
    db: AsyncSession, *, after_id: uuid.UUID, limit: int
) -> tuple[list[IndexDoc], uuid.UUID]:
    """按 id 升序取一窗已发布行并映射成文档（全量重建索引）。"""
    rows = (
        (
            await db.execute(
                select(ContentItem)
                .where(
                    ContentItem.id > after_id,
                    ContentItem.status == ContentStatus.PUBLISHED,
                    ContentItem.deleted_at.is_(None),
                )
                .order_by(ContentItem.id)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return [], after_id
    names = await get_user_display_names(db, {r.author_id for r in rows if r.author_id})
    docs = [
        build_doc(r, names.get(r.author_id, "") if r.author_id else "") for r in rows
    ]
    return docs, rows[-1].id


def select_published_by_ids(ids: list[uuid.UUID]) -> Select[ContentItem]:
    """按 id 批量取**已发布**行（引擎命中后的权威回填）。"""
    return select(ContentItem).where(
        ContentItem.id.in_(ids),
        ContentItem.status == ContentStatus.PUBLISHED,
        ContentItem.deleted_at.is_(None),
    )


def select_matching(
    term: str,
    content_type: str | None,
    *,
    offset: int = 0,
    limit: int = 20,
) -> Select[ContentItem]:
    """PG 路径的命中行：按 ``ts_rank`` 倒序、再按 id 倒序分页。"""
    query, conditions = _match(term, content_type)
    rank = func.ts_rank(ContentItem.search_vector, query)
    return (
        select(ContentItem)
        .where(*cast(Any, conditions), ContentItem.deleted_at.is_(None))
        .order_by(rank.desc().nulls_last(), ContentItem.id.desc())
        .offset(offset)
        .limit(limit)
    )


# ———————— 板块检索投影（统一 /search 的 board 分支）————————


def _board_conditions(term: str) -> list[Any]:
    """公开活跃板块：title/description/slug 子串命中即入选。"""
    pattern = _like_pattern(term)
    return [
        Board.status == "active",
        Board.is_public.is_(True),
        or_(
            Board.title.ilike(pattern, escape=_LIKE_ESCAPE),
            Board.description.ilike(pattern, escape=_LIKE_ESCAPE),
            Board.slug.ilike(pattern, escape=_LIKE_ESCAPE),
        ),
    ]


def board_search_select(term: str) -> Select[uuid.UUID, str, Any, datetime.datetime]:
    """板块侧检索分支：``(id, source, rank, created_at)``，供 search 直接分页。"""
    pattern = _like_pattern(term)
    rank = case(
        (Board.title.ilike(pattern, escape=_LIKE_ESCAPE), 2),
        else_=0,
    ) + case(
        (
            or_(
                Board.description.ilike(pattern, escape=_LIKE_ESCAPE),
                Board.slug.ilike(pattern, escape=_LIKE_ESCAPE),
            ),
            1,
        ),
        else_=0,
    )
    return select(
        Board.id.label("id"),
        literal("board").label("source"),
        rank.label("rank"),
        Board.created_at.label("created_at"),
    ).where(*cast(Any, _board_conditions(term)))


async def board_search_count(db: AsyncSession, term: str) -> int:
    return int(
        await db.scalar(
            select(func.count()).select_from(Board).where(*cast(Any, _board_conditions(term)))
        )
        or 0
    )


def select_board_rows_by_ids(ids: list[uuid.UUID]) -> Select:
    """按 id 批量取公开活跃板块（权威回查口径同源）。"""
    return select(Board).where(
        Board.id.in_(ids), Board.status == "active", Board.is_public.is_(True)
    )


# ———————— 标签检索 / 聚合计数 / 榜单投影（统一 /search 的标签分支与 landing 端点）——————


def _tag_contains(tag: str) -> Any:
    """严格标签成员匹配：``tags`` 列存 JSON 数组文本，cast jsonb 后做 ``@>`` 包含。

    与普通 ``q`` 检索的 ILIKE 子串命中不同——标签检索只匹配「恰好持有该标签」的内容，
    标签名出现在正文里不算命中。
    """
    return ContentItem.tags.cast(JSONB).contains(literal([tag], type_=JSONB))


def _base_published() -> list[Any]:
    return [
        ContentItem.status == ContentStatus.PUBLISHED,
        ContentItem.deleted_at.is_(None),
    ]


def _tag_conditions(tag: str, content_type: str | None) -> list[Any]:
    conditions = [*_base_published(), _tag_contains(tag)]
    if content_type:
        conditions.append(ContentItem.content_type == content_type)
    return conditions


def tag_rows_select(
    tag: str,
    content_type: str | None,
    *,
    offset: int = 0,
    limit: int = 20,
) -> Select[ContentItem]:
    """标签检索命中行：互动热度排序，再按发布时间倒序分页（无检索词可参与 ts_rank）。"""
    activity = func.coalesce(ContentItem.published_at, ContentItem.created_at)
    score = ContentItem.like_count * 2 + ContentItem.comment_count * 3
    return (
        select(ContentItem)
        .where(*cast(Any, _tag_conditions(tag, content_type)))
        .order_by(score.desc(), activity.desc(), ContentItem.id.desc())
        .offset(offset)
        .limit(limit)
    )


async def tag_count(
    db: AsyncSession, tag: str, content_type: str | None = None
) -> int:
    return int(
        await db.scalar(
            select(func.count())
            .select_from(ContentItem)
            .where(*cast(Any, _tag_conditions(tag, content_type)))
        )
        or 0
    )


async def search_type_counts(db: AsyncSession, term: str) -> dict[str, int]:
    """统一 ``/search/counts``：一条 GROUP BY 查询给出各内容类型的命中数。"""
    _, conditions = _match(term, None)
    rows = await db.execute(
        select(ContentItem.content_type, func.count())
        .where(*cast(Any, conditions), ContentItem.deleted_at.is_(None))
        .group_by(ContentItem.content_type)
    )
    return {ctype: int(count) for ctype, count in rows.all()}


async def tag_cooccurrence_rows(db: AsyncSession, tag: str, *, limit: int) -> list[str]:
    """持有该标签的已发布内容的 ``tags`` JSON 原文（近 ``limit`` 条，新→旧）。

    共现统计在 search 侧对这批 JSON 文本解析计数——样本有界，避免全表聚合。
    """
    rows = await db.execute(
        select(ContentItem.tags)
        .where(*cast(Any, _tag_conditions(tag, None)))
        .order_by(ContentItem.created_at.desc(), ContentItem.id.desc())
        .limit(limit)
    )
    return [row[0] for row in rows.all()]


async def recent_tag_samples(db: AsyncSession, *, limit: int) -> list[str]:
    """近期已发布内容的 ``tags`` JSON 原文样本（无标签过滤，新→旧）。

    搜索联想的标签候选源：search 侧对样本解析后做前缀过滤与计数，样本有界。
    """
    rows = await db.execute(
        select(ContentItem.tags)
        .where(*cast(Any, _base_published()))
        .order_by(ContentItem.created_at.desc(), ContentItem.id.desc())
        .limit(limit)
    )
    return [row[0] for row in rows.all()]


def premium_rows_select(days: int | None, *, limit: int = 10) -> Select[ContentItem]:
    """精品榜：已发布内容按 ``点赞×2 + 评论×3 + 浏览÷10`` 全时段（可选窗口）排序。

    与热议榜的差别：热议看时间窗内的互动热度（短期话题），精品榜叠加浏览量看
    长尾质量；``days=None`` 即全时段。
    """
    activity = func.coalesce(ContentItem.published_at, ContentItem.created_at)
    score = (
        ContentItem.like_count * 2
        + ContentItem.comment_count * 3
        + ContentItem.view_count / 10
    )
    conditions = _base_published()
    if days is not None:
        conditions.append(
            activity
            >= datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=days)
        )
    return (
        select(ContentItem)
        .where(*cast(Any, conditions))
        .order_by(score.desc(), activity.desc(), ContentItem.id.desc())
        .limit(limit)
    )


def recommend_rows_select(
    board_ids: list[uuid.UUID], *, limit: int = 6
) -> Select[ContentItem]:
    """兴趣推荐：关注板块内的已发布内容，按发布时间倒序一窗。"""
    activity = func.coalesce(ContentItem.published_at, ContentItem.created_at)
    return (
        select(ContentItem)
        .where(
            *cast(
                Any,
                [*_base_published(), ContentItem.board_id.in_(board_ids)],
            )
        )
        .order_by(activity.desc(), ContentItem.id.desc())
        .limit(limit)
    )


def active_authors_select(days: int, *, limit: int) -> Select:
    """活跃人员：窗口内已发布内容按作者聚合，互动分（赞×2+评×3）降序。

    返回行形状：``(author_id, content_count, engagement)``。
    """
    activity = func.coalesce(ContentItem.published_at, ContentItem.created_at)
    engagement = func.sum(ContentItem.like_count * 2 + ContentItem.comment_count * 3)
    return (
        select(
            ContentItem.author_id.label("author_id"),
            func.count().label("content_count"),
            engagement.label("engagement"),
        )
        .where(
            *cast(
                Any,
                [
                    *_base_published(),
                    ContentItem.author_id.is_not(None),
                    activity
                    >= datetime.datetime.now(datetime.UTC)
                    - datetime.timedelta(days=days),
                ],
            )
        )
        .group_by(ContentItem.author_id)
        .order_by(engagement.desc(), func.count().desc(), ContentItem.author_id)
        .limit(limit)
    )
