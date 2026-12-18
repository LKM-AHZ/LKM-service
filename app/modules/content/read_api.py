"""content 域对外只读 API（``core.ports.content`` 的实现去处）。

只返回**不可变的摘要对象**，不把 ORM 实例交给调用方：跨域持有可变行会让「谁负责 flush」
变得模糊，而调用方（通知、后台）只需要几个字段。
"""

from __future__ import annotations

import datetime
import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.content.models import (
    Board,
    BoardApplication,
    ContentItem,
    ContentLike,
    ContentStatus,
    ContentType,
)


@dataclass(frozen=True)
class ItemBrief:
    id: uuid.UUID
    title: str
    author_id: uuid.UUID | None
    # 订阅 fanout 所需的分类轴与可见性（notification 域只拿摘要，不直读 content 表）
    board_id: uuid.UUID
    column_id: uuid.UUID | None
    tags: tuple[str, ...]
    status: str


def _parse_tags(raw: str | None) -> tuple[str, ...]:
    """``content_items.tags`` 是 JSON 数组文本；坏值/空值一律视为无标签。"""
    if not raw:
        return ()
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return ()
    if not isinstance(value, list):
        return ()
    return tuple(str(t) for t in value if isinstance(t, str) and t.strip())


async def item_brief(db: AsyncSession, item_id: uuid.UUID) -> ItemBrief | None:
    """未软删的内容项摘要。"""
    row = await db.scalar(
        select(ContentItem).where(
            ContentItem.id == item_id, ContentItem.deleted_at.is_(None)
        )
    )
    if row is None:
        return None
    return ItemBrief(
        id=row.id,
        title=row.title,
        author_id=row.author_id,
        board_id=row.board_id,
        column_id=row.column_id,
        tags=_parse_tags(row.tags),
        status=str(row.status),
    )


async def get_item_info(db: AsyncSession, item_id: uuid.UUID) -> Any:
    """内容项完整只读视图（``ContentItemInfo``）；发布后回读详情用。"""
    from app.modules.content.service import get_item

    return await get_item(db, item_id)


async def count_discussions(db: AsyncSession) -> int:
    """讨论帖总数（不含软删）。"""
    value = await db.scalar(
        select(func.count(ContentItem.id)).where(
            ContentItem.content_type == ContentType.DISCUSSION,
            ContentItem.deleted_at.is_(None),
        )
    )
    return int(value or 0)


async def daily_discussion_counts(
    db: AsyncSession, start: datetime.date, days: int
) -> dict[datetime.date, int]:
    """讨论帖按日增量（UTC 日期分桶）。查询失败返回空 dict（后台统计 fail-open）。"""
    out: dict[datetime.date, int] = {}
    try:
        day_expr = func.date(func.timezone("UTC", ContentItem.created_at))
        start_dt = datetime.datetime.combine(
            start, datetime.datetime.min.time(), tzinfo=datetime.UTC
        )
        end_dt = start_dt + datetime.timedelta(days=days)
        stmt = select(day_expr.label("d"), func.count()).where(
            ContentItem.created_at >= start_dt,
            ContentItem.created_at < end_dt,
            ContentItem.content_type == ContentType.DISCUSSION,
            ContentItem.deleted_at.is_(None),
        )
        rows = (await db.execute(stmt.group_by("d"))).all()
    except Exception:
        return out
    for row in rows:
        raw = row[0]
        if raw is None:
            continue
        out[datetime.date.fromisoformat(str(raw))] = int(row[1])
    return out


async def _pending(
    db: AsyncSession, model: Any
) -> tuple[int, datetime.datetime | None]:
    row = (
        await db.execute(
            select(func.count(model.id), func.min(model.created_at)).where(
                model.status == "pending"
            )
        )
    ).one()
    return int(row[0]), row[1]


# content_items.status → 对外的 ColumnPostStatus（columns 域 DTO 兼容枚举）。
_COLUMN_POST_STATUS: dict[str, str] = {
    "published": "published",
    "draft": "draft",
    "pending": "draft",
    "rejected": "archived",
}


def column_post_view(row: ContentItem) -> dict[str, Any]:
    """连载行的对外投影（字段与 columns 域 ``ColumnPostInfo`` 对齐）。

    连载已收敛到 ``content_items``（``content_type='column_post'``），columns 域
    不能直读本域 ORM，经端口拿这份纯字典再转 DTO。
    """
    return {
        "id": row.id,
        "column_id": row.column_id,
        "author_id": row.author_id or uuid.UUID(int=0),
        "title": row.title,
        "summary": row.summary,
        "content": row.content,
        "cover_image": row.cover,
        "view_count": row.view_count,
        "like_count": row.like_count,
        "comment_count": row.comment_count,
        "status": _COLUMN_POST_STATUS.get(str(row.status), "draft"),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "published_at": row.published_at,
    }


def _column_post_conditions(column_id: uuid.UUID) -> list[Any]:
    return [
        ContentItem.content_type == ContentType.COLUMN_POST,
        ContentItem.column_id == column_id,
        ContentItem.deleted_at.is_(None),
    ]


async def list_column_posts(
    db: AsyncSession,
    column_id: uuid.UUID,
    *,
    offset: int = 0,
    limit: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    """某专栏下的连载分页（未软删），按 id 倒序；返回 ``(投影列表, total)``。"""
    conditions = _column_post_conditions(column_id)
    total = int(
        await db.scalar(
            select(func.count()).select_from(ContentItem).where(*conditions)
        )
        or 0
    )
    rows = (
        (
            await db.execute(
                select(ContentItem)
                .where(*conditions)
                .order_by(ContentItem.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [column_post_view(r) for r in rows], total


async def get_column_post(
    db: AsyncSession,
    post_id: uuid.UUID,
    column_id: uuid.UUID | None = None,
) -> dict[str, Any] | None:
    """单条连载投影（未软删）；``column_id`` 给定时限定属于该专栏。不存在返回 None。"""
    conditions = [
        ContentItem.id == post_id,
        ContentItem.content_type == ContentType.COLUMN_POST,
        ContentItem.deleted_at.is_(None),
    ]
    if column_id is not None:
        conditions.append(ContentItem.column_id == column_id)
    row = await db.scalar(select(ContentItem).where(*conditions))
    return None if row is None else column_post_view(row)


async def find_board_id(db: AsyncSession, slug: str) -> uuid.UUID | None:
    """按 slug 查板块 id（只读，不建）。"""
    return await db.scalar(select(Board.id).where(Board.slug == slug))


async def visible_board_exists(db: AsyncSession, board_id: uuid.UUID) -> bool:
    """该板块是否**公开可见**（``status='active' AND is_public``）。

    供 qa / projects / exam 归属板块时做前置校验：跨模块只能经端口问 content，
    不能 import ``content.models``（import-linter 契约禁止业务模块互相依赖）。
    """
    return (
        await db.scalar(
            select(Board.id).where(
                Board.id == board_id,
                Board.status == "active",
                Board.is_public.is_(True),
            )
        )
    ) is not None


def visible_board_ids_select() -> Any:
    """公开可见板块 id 的**可 IN 子查询**（未执行）。

    供 qa / projects 的时间线源在自建查询里过滤「挂在已停用或私有板块上的条目」：
    这些域不能 import ``content.models``，但过滤口径必须与 content 域一致，
    否则把条目挂到停用板块后它仍会出现在全站时间线里。
    """
    return select(Board.id).where(Board.status == "active", Board.is_public.is_(True))


async def pending_board_applications(
    db: AsyncSession,
) -> tuple[int, datetime.datetime | None]:
    """待审版块申请：``(数量, 最早提交时间)``。"""
    return await _pending(db, BoardApplication)


async def bookmark_count(db: AsyncSession, content_id: uuid.UUID) -> int | None:
    """当前收藏计数；内容行不存在（含软删）返回 None。"""
    value = await db.scalar(
        select(ContentItem.bookmark_count).where(
            ContentItem.id == content_id,
            ContentItem.deleted_at.is_(None),
        )
    )
    return None if value is None else int(value)


async def bump_bookmark_count(
    db: AsyncSession, content_id: uuid.UUID, delta: int
) -> int | None:
    """原子增减 ``bookmark_count`` 并返回即时读数（下限 0）；行不存在返回 None。"""
    result = await db.execute(
        sa_update(ContentItem)
        .where(
            ContentItem.id == content_id,
            ContentItem.deleted_at.is_(None),
        )
        .values(bookmark_count=func.greatest(ContentItem.bookmark_count + delta, 0))
        .returning(ContentItem.bookmark_count)
    )
    row = result.first()
    return None if row is None else int(row[0])


async def exists_content(db: AsyncSession, content_id: uuid.UUID) -> bool:
    """内容行是否存在（浏览上报的 404 前置判定）。"""
    return (
        await db.scalar(
            select(ContentItem.id).where(
                ContentItem.id == content_id,
                ContentItem.deleted_at.is_(None),
            )
        )
    ) is not None


async def list_liked_items(
    db: AsyncSession, user_id: uuid.UUID, *, offset: int, limit: int
) -> tuple[list[dict[str, Any]], int]:
    """用户赞过的内容分页（未软删），按点赞时间倒序。

    返回不可变摘要字典，调用方不持有 ORM 行；总数与分页同一条查询口径。
    """
    total = int(
        await db.scalar(
            select(func.count())
            .select_from(ContentLike)
            .join(ContentItem, ContentItem.id == ContentLike.content_id)
            .where(
                ContentLike.user_id == user_id,
                ContentItem.deleted_at.is_(None),
            )
        )
        or 0
    )
    rows = (
        await db.execute(
            select(
                ContentItem.id,
                ContentItem.content_type,
                ContentItem.title,
                ContentItem.slug,
                ContentItem.board_id,
                ContentLike.created_at,
            )
            .join(ContentLike, ContentLike.content_id == ContentItem.id)
            .where(
                ContentLike.user_id == user_id,
                ContentItem.deleted_at.is_(None),
            )
            .order_by(ContentLike.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
    ).all()
    items = [
        {
            "content_id": row[0],
            "content_type": row[1],
            "title": row[2],
            "slug": row[3],
            "board_id": row[4],
            "created_at": row[5],
        }
        for row in rows
    ]
    return items, total


async def item_counts(
    db: AsyncSession, content_id: uuid.UUID
) -> tuple[int, int] | None:
    """``(like_count, bookmark_count)``；内容行不存在（含软删）返回 None。"""
    row = (
        await db.execute(
            select(ContentItem.like_count, ContentItem.bookmark_count).where(
                ContentItem.id == content_id,
                ContentItem.deleted_at.is_(None),
            )
        )
    ).first()
    if row is None:
        return None
    return int(row[0]), int(row[1])


async def liked_by(db: AsyncSession, content_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    """该用户是否点赞过该内容。"""
    return (
        await db.scalar(
            select(ContentLike.content_id).where(
                ContentLike.content_id == content_id,
                ContentLike.user_id == user_id,
            )
        )
    ) is not None


def content_brief_view() -> Any:
    """内容摘要的**可 join 子查询**（``id`` / ``content_type`` / ``title`` / ``slug`` / ``board_id``）。

    供其他域在自己的分页 SQL 里 join：既保住单条语句的分页与排序语义，又不必 import
    ``content.models``。已软删的行不进视图（与历史 join 过滤等价）。
    """
    return (
        select(
            ContentItem.id.label("id"),
            ContentItem.content_type.label("content_type"),
            ContentItem.title.label("title"),
            ContentItem.slug.label("slug"),
            ContentItem.board_id.label("board_id"),
        )
        .where(ContentItem.deleted_at.is_(None))
        .subquery("content_brief")
    )


def board_brief_view() -> Any:
    """板块摘要的可 join 子查询（``id`` / ``title``）。"""
    return select(Board.id.label("id"), Board.title.label("title")).subquery(
        "board_brief"
    )


async def author_totals(
    db: AsyncSession, author_ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, int]]:
    """按作者汇总已发布内容的 ``(条目数, 点赞数)``；无作者直接返回空表。"""
    if not author_ids:
        return {}
    rows = (
        await db.execute(
            select(
                ContentItem.author_id,
                func.count(),
                func.coalesce(func.sum(ContentItem.like_count), 0),
            )
            .where(
                ContentItem.author_id.in_(author_ids),
                ContentItem.deleted_at.is_(None),
                ContentItem.status == ContentStatus.PUBLISHED,
            )
            .group_by(ContentItem.author_id)
        )
    ).all()
    return {row[0]: (int(row[1]), int(row[2])) for row in rows if row[0] is not None}


async def author_reaction_totals(
    db: AsyncSession, author_ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, int]]:
    """按作者汇总帖子表情的 ``(点赞, 点踩)``；无作者直接返回空表。

    点踩不在内容域（``content_items`` 无 dislike 列），只在帖子表情上，故这里查询
    ``posts`` / ``post_reactions``，按 ``attitude``（0=赞、2=踩）计数。
    """
    if not author_ids:
        return {}
    from app.modules.posts.models import Post, PostReaction

    rows = (
        await db.execute(
            select(
                Post.account_id,
                func.count().filter(PostReaction.attitude == 0),
                func.count().filter(PostReaction.attitude == 2),
            )
            .join(Post, Post.id == PostReaction.post_id)
            .where(
                Post.account_id.in_(author_ids),
                Post.deleted_at.is_(None),
            )
            .group_by(Post.account_id)
        )
    ).all()
    return {row[0]: (int(row[1]), int(row[2])) for row in rows if row[0] is not None}


async def daily_published_counts(
    db: AsyncSession,
    author_ids: list[uuid.UUID],
    *,
    start: datetime.datetime,
    end: datetime.datetime,
) -> dict[datetime.date, int]:
    """作者集合在 ``[start, end)`` 内按 UTC 日分桶的已发布条目数。"""
    if not author_ids:
        return {}
    day = func.date_trunc("day", ContentItem.created_at).label("day")
    rows = (
        await db.execute(
            select(day, func.count())
            .where(
                ContentItem.author_id.in_(author_ids),
                ContentItem.deleted_at.is_(None),
                ContentItem.status == ContentStatus.PUBLISHED,
                ContentItem.created_at >= start,
                ContentItem.created_at < end,
            )
            .group_by(day)
            .order_by(day)
        )
    ).all()
    return {row[0].date(): int(row[1]) for row in rows}


async def discovery_boards(db: AsyncSession) -> list[dict[str, Any]]:
    count = func.count(ContentItem.id)
    rows = (
        await db.execute(
            select(
                Board.id,
                Board.slug,
                Board.title,
                Board.description,
                count.label("activity"),
            )
            .outerjoin(
                ContentItem,
                (ContentItem.board_id == Board.id)
                & (ContentItem.status == "published")
                & ContentItem.deleted_at.is_(None),
            )
            .where(Board.is_public.is_(True), Board.status == "active")
            .group_by(Board.id)
            .order_by(count.desc(), Board.id)
            .limit(200)
        )
    ).all()
    return [
        dict(
            id=str(r.id),
            slug=r.slug,
            title=r.title,
            description=r.description,
            activity=r.activity,
        )
        for r in rows
    ]
