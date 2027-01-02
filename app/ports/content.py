"""content 域端口：内容摘要（读）与问答条目落库（写）。

notification 解析行为事件时要回查内容的标题与作者，原先直接读 ``content.models``。
摘要形态由 content 域定义（``read_api`` 的数据类），调用方只读字段，不持有 ORM 实例。

``publish_qa_item`` 是唯一一项写入：步骤 9 把问答拆成独立域后，「提问同步为论坛可见条目」
不再能在 qa 里直接写 ``content_items``，改为由 content 提供同事务写入口（``content_write``）。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ports.registry import get


async def list_liked_items(
    db: AsyncSession, user_id: uuid.UUID, *, offset: int, limit: int
) -> tuple[list[dict[str, Any]], int]:
    """用户赞过的内容摘要分页（按点赞时间倒序）。"""
    return await get("content_read").list_liked_items(
        db, user_id, offset=offset, limit=limit
    )


async def item_brief(db: AsyncSession, item_id: uuid.UUID) -> Any:
    """未软删的内容项摘要（``id`` / ``title`` / ``author_id``）；不存在返回 None。"""
    return await get("content_read").item_brief(db, item_id)


async def qa_answer_brief(db: AsyncSession, answer_id: uuid.UUID) -> Any:
    """问答回答摘要（``id`` / ``question_id`` / ``author_id``）。"""
    return await get("content_read").qa_answer_brief(db, answer_id)


async def qa_question_brief(db: AsyncSession, question_id: uuid.UUID) -> Any:
    """问答问题摘要（``id`` / ``title`` / ``bounty_per_person``）。"""
    return await get("content_read").qa_question_brief(db, question_id)


async def count_discussions(db: AsyncSession) -> int:
    """讨论帖总数（不含软删）。"""
    return await get("content_read").count_discussions(db)


async def daily_discussion_counts(
    db: AsyncSession, start: Any, days: int
) -> dict[Any, int]:
    """讨论帖按日增量（UTC 日期分桶）。"""
    return await get("content_read").daily_discussion_counts(db, start, days)


async def pending_board_applications(
    db: AsyncSession,
) -> tuple[int, Any]:
    """待审版块申请：``(数量, 最早提交时间)``。"""
    return await get("content_read").pending_board_applications(db)


def search_select(term: str, content_type: str | None) -> Any:
    """内容侧检索分支：``(id, source, rank, created_at)``，供 search 做 UNION。"""
    return get("content_read").search_select(term, content_type)


async def search_count(db: AsyncSession, term: str, content_type: str | None) -> int:
    """内容命中数（PG 路径分页总数）。"""
    return await get("content_read").search_count(db, term, content_type)


def select_matching(
    term: str, content_type: str | None, *, offset: int, limit: int
) -> Any:
    """PG 路径的命中行（未执行）。"""
    return get("content_read").select_matching(
        term, content_type, offset=offset, limit=limit
    )


def select_published_by_ids(ids: list[uuid.UUID]) -> Any:
    """按 id 批量取已发布行（未执行）。"""
    return get("content_read").select_published_by_ids(ids)


def tag_rows_select(
    tag: str, content_type: str | None, *, offset: int, limit: int
) -> Any:
    """标签检索命中行（未执行）：严格 JSON 成员匹配，互动热度排序。"""
    return get("content_read").tag_rows_select(
        tag, content_type, offset=offset, limit=limit
    )


async def tag_count(
    db: AsyncSession, tag: str, content_type: str | None = None
) -> int:
    """标签检索命中数（严格 JSON 成员匹配）。"""
    return await get("content_read").tag_count(db, tag, content_type)


async def search_type_counts(db: AsyncSession, term: str) -> dict[str, int]:
    """统一搜索计数：各内容类型的命中数（一条 GROUP BY）。"""
    return await get("content_read").search_type_counts(db, term)


async def tag_cooccurrence_rows(
    db: AsyncSession, tag: str, *, limit: int
) -> list[str]:
    """持有该标签内容的 tags JSON 原文样本（共现统计用，新→旧）。"""
    return await get("content_read").tag_cooccurrence_rows(db, tag, limit=limit)


async def recent_tag_samples(db: AsyncSession, *, limit: int) -> list[str]:
    """近期已发布内容的 tags JSON 原文样本（搜索联想候选源）。"""
    return await get("content_read").recent_tag_samples(db, limit=limit)


def premium_rows_select(days: int | None, *, limit: int) -> Any:
    """精品榜行（未执行）：互动分 + 浏览量排序。"""
    return get("content_read").premium_rows_select(days, limit=limit)


def recommend_rows_select(board_ids: list[uuid.UUID], *, limit: int) -> Any:
    """兴趣推荐行（未执行）：关注板块内最新已发布内容。"""
    return get("content_read").recommend_rows_select(board_ids, limit=limit)


def active_authors_select(days: int, *, limit: int) -> Any:
    """活跃人员聚合行（未执行）：``(author_id, content_count, engagement)``。"""
    return get("content_read").active_authors_select(days, limit=limit)


async def index_doc(db: AsyncSession, item_id: uuid.UUID) -> Any:
    """可索引则返回索引文档，否则 None。"""
    return await get("content_read").index_doc(db, item_id)


async def index_docs_batch(db: AsyncSession, *, after_id: uuid.UUID, limit: int) -> Any:
    """按 id 升序取一窗已发布文档（全量重建索引）。"""
    return await get("content_read").index_docs_batch(
        db, after_id=after_id, limit=limit
    )


def content_brief_view() -> Any:
    """内容摘要的可 join 子查询（``id``/``content_type``/``title``/``slug``/``board_id``）。"""
    return get("content_read").content_brief_view()


def board_brief_view() -> Any:
    """板块摘要的可 join 子查询（``id``/``title``）。"""
    return get("content_read").board_brief_view()


async def bookmark_count(db: AsyncSession, content_id: uuid.UUID) -> Any:
    """当前收藏计数；行不存在（含软删）返回 None。"""
    return await get("content_read").bookmark_count(db, content_id)


async def bump_bookmark_count(
    db: AsyncSession, content_id: uuid.UUID, delta: int
) -> Any:
    """原子增减 ``bookmark_count`` 并返回即时读数。"""
    return await get("content_read").bump_bookmark_count(db, content_id, delta)


async def exists_content(db: AsyncSession, content_id: uuid.UUID) -> bool:
    """内容行是否存在。"""
    return await get("content_read").exists_content(db, content_id)


async def item_counts(
    db: AsyncSession, content_id: uuid.UUID
) -> tuple[int, int] | None:
    """``(like_count, bookmark_count)``。"""
    return await get("content_read").item_counts(db, content_id)


async def liked_by(db: AsyncSession, content_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    """该用户是否点赞过该内容。"""
    return await get("content_read").liked_by(db, content_id, user_id)


def select_feed_source(
    kind: str,
    *,
    author_ids: Any,
    board_ids: Any,
    before_time: Any,
    before_id: Any,
    after_time: Any,
    after_id: Any,
    limit: int,
) -> Any:
    """按 kind（discussion/article/column/qa/blog）取一窗时间线源行（未执行）。"""
    return get("content_read").select_feed_source(
        kind,
        author_ids=author_ids,
        board_ids=board_ids,
        before_time=before_time,
        before_id=before_id,
        after_time=after_time,
        after_id=after_id,
        limit=limit,
    )


async def publish_qa_item(
    db: AsyncSession,
    *,
    author_id: uuid.UUID,
    question_id: uuid.UUID,
    title: str,
    content: str,
    excerpt: str,
    board_id: uuid.UUID | None = None,
) -> Any:
    """把一条提问同步为论坛可见条目（``content_type='qa'``，同事务）。

    ``board_id`` 为空时由 content 侧回落历史行为（挂自动创建的 ``qa`` 板块）。
    """
    return await get("content_write").publish_qa_item(
        db,
        author_id=author_id,
        question_id=question_id,
        title=title,
        content=content,
        excerpt=excerpt,
        board_id=board_id,
    )


async def require_content_item(db: AsyncSession, item_id: uuid.UUID) -> Any:
    """断言内容项存在且未软删（不存在抛 content 域的 CONTENT_NOT_FOUND）。"""
    return await get("content_write").require_content_item(db, item_id)


async def lock_content_item(db: AsyncSession, item_id: uuid.UUID) -> Any:
    """锁住内容项行（同事务串行化同帖互动），已软删/不存在抛 CONTENT_NOT_FOUND。"""
    return await get("content_write").lock_content_item(db, item_id)


async def bump_comment_count(db: AsyncSession, item_id: uuid.UUID, delta: int) -> int:
    """把帖子的 ``comment_count`` 写穿加减（下限 0），返回新值。"""
    return await get("content_write").bump_comment_count(db, item_id, delta)


async def get_item_info(db: AsyncSession, item_id: uuid.UUID) -> Any:
    """内容项完整只读视图（``app.contracts.content.ContentItemInfo``）。"""
    return await get("content_read").get_item_info(db, item_id)


async def author_totals(
    db: AsyncSession, author_ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, int]]:
    """按作者汇总已发布内容的 ``(条目数, 点赞数)``；无作者返回空表。"""
    return await get("content_read").author_totals(db, author_ids)


async def author_reaction_totals(
    db: AsyncSession, author_ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, int]]:
    """按作者汇总帖子表情的 ``(点赞数, 点踩数)``；无作者返回空表。

    ``author_totals`` 来自内容域的 ``like_count``（无点踩概念），点踩只有帖子表情
    （``PostReaction.attitude == 2``）才有，故单独一个端口方法喂 ``downvote_received``。
    """
    return await get("content_read").author_reaction_totals(db, author_ids)


async def daily_published_counts(
    db: AsyncSession,
    author_ids: list[uuid.UUID],
    *,
    start: Any,
    end: Any,
) -> dict[Any, int]:
    """作者集合在窗口内按 UTC 日期分桶的已发布条目数。"""
    return await get("content_read").daily_published_counts(
        db, author_ids, start=start, end=end
    )


async def ensure_board(db: AsyncSession, slug: str) -> uuid.UUID:
    """按 slug 取板块 id，不存在则原子创建（博客发布用）。"""
    return await get("content_write").ensure_board(db, slug)


async def publish_blog_item(
    db: AsyncSession,
    owner_id: uuid.UUID,
    *,
    board_id: uuid.UUID,
    slug: str | None,
    title: str,
    content: str,
    summary: str | None,
    cover: str | None,
    tags: list[str],
) -> uuid.UUID:
    """把博客发布产物落成一条 ``content_items``（同事务，幂等）。"""
    return await get("content_write").publish_blog_item(
        db,
        owner_id,
        board_id=board_id,
        slug=slug,
        title=title,
        content=content,
        summary=summary,
        cover=cover,
        tags=tags,
    )


async def list_column_posts(
    db: AsyncSession,
    column_id: uuid.UUID,
    *,
    offset: int = 0,
    limit: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    """某专栏下的连载分页投影：``(列表, total)``（连载存于 content_items）。"""
    return await get("content_read").list_column_posts(
        db, column_id, offset=offset, limit=limit
    )


async def get_column_post(
    db: AsyncSession,
    post_id: uuid.UUID,
    column_id: uuid.UUID | None = None,
) -> dict[str, Any] | None:
    """单条连载投影；不存在/不属于该专栏返回 None。"""
    return await get("content_read").get_column_post(db, post_id, column_id)


async def create_column_post(
    db: AsyncSession,
    *,
    column_id: uuid.UUID,
    author_id: uuid.UUID,
    title: str,
    summary: str | None,
    content: str,
    cover_image: str | None = None,
) -> dict[str, Any]:
    """发布一条专栏连载（落 ``content_items``，同事务返回投影）。"""
    return await get("content_write").create_column_post(
        db,
        column_id=column_id,
        author_id=author_id,
        title=title,
        summary=summary,
        content=content,
        cover_image=cover_image,
    )


async def find_board_id(db: AsyncSession, slug: str) -> uuid.UUID | None:
    """按 slug 查板块 id（只读，不存在返回 None）；不自动建。"""
    return await get("content_read").find_board_id(db, slug)


async def visible_board_exists(db: AsyncSession, board_id: uuid.UUID) -> bool:
    """板块是否公开可见（在用且公开）。qa/projects/exam 归属板块时的前置校验。"""
    return await get("content_read").visible_board_exists(db, board_id)


def visible_board_ids_select() -> Any:
    """公开可见板块 id 的可 IN 子查询（未执行）；供其他域的时间线源过滤板块可见性。"""
    return get("content_read").visible_board_ids_select()


async def discovery_boards(db: AsyncSession) -> list[dict[str, Any]]:
    """公开且在用的板块及其公开内容活跃度。"""
    return await get("content_read").discovery_boards(db)


# ———————— 板块检索投影（统一 /search 的 board 分支）————————


def board_search_select(term: str) -> Any:
    """板块检索分支（未执行）：``(id, source, rank, created_at)``。"""
    return get("content_read").board_search_select(term)


async def board_search_count(db: AsyncSession, term: str) -> int:
    """板块命中数。"""
    return await get("content_read").board_search_count(db, term)


def select_board_rows_by_ids(ids: list[uuid.UUID]) -> Any:
    """按 id 批量取公开活跃板块（未执行）。"""
    return get("content_read").select_board_rows_by_ids(ids)
