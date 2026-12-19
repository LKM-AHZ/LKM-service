"""content 域对外写入 API（``core.ports.content.publish_qa_item`` 的实现去处）。

跨域写入一律经端口，调用方（qa）不持有 content 的 ORM：本文件把「提问同步为论坛可见
条目」整段 SQL 与副作用留在属主域内，语义与拆分前逐字一致（同事务、发内容事件、计入
qa 类产出指标、bump content 集合版本）。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import bump_collection_version
from app.db.base import now_iso
from app.err import BizError
from app.metrics import post_created_total
from app.modules.content.counters import bump_content_counter
from app.modules.content.errors import ContentErr
from app.modules.content.events import enqueue_content_event
from app.modules.content.models import ContentItem
from app.modules.content.read_api import column_post_view
from app.modules.content.repository import BoardRepository, ContentItemRepository
from app.ports import columns as columns_port


async def _ensure_qa_board(db: AsyncSession) -> uuid.UUID:
    """确保存在 qa 板块（统一分类轴），QA 提问的论坛条目挂到它。"""
    repo = BoardRepository(db)
    existing = await repo.get_by_slug("qa")
    if existing is not None:
        return existing.id
    board = await repo.create(slug="qa", title="问答", description="用户提问与解答")
    return board.id


async def publish_qa_item(
    db: AsyncSession,
    *,
    author_id: uuid.UUID,
    question_id: uuid.UUID,
    title: str,
    content: str,
    excerpt: str,
    board_id: uuid.UUID | None = None,
) -> None:
    """QA 提问同步为论坛可见条目（content_items，content_type='qa'）。

    ``board_id`` 由提问自带（板块归属）；为空时回落历史行为——挂到自动创建的 ``qa`` 板块，
    保证存量调用方与未归属板块的提问仍能在论坛看到。
    """
    resolved_board_id = board_id if board_id is not None else await _ensure_qa_board(db)
    item = ContentItem(
        content_type="qa",
        board_id=resolved_board_id,
        author_id=author_id,
        qa_question_id=question_id,
        title=title,
        excerpt=excerpt,
        content=content,
        tags="[]",
        status="published",
    )
    await ContentItemRepository(db).add(item)
    await enqueue_content_event(db, item)
    # M0.5.2：QA 提问同步为论坛可见的 content_items 条目，视作一次 qa 类产出。
    post_created_total.labels("qa").inc()
    # QA 提问同步落成 content_items 会增加统一内容列表的计数，需 bump content 集合版本
    await bump_collection_version("content")


async def _ensure_column_board(db: AsyncSession) -> uuid.UUID:
    """未挂板块专栏的连载兜底板块（``content_items.board_id`` NOT NULL）。"""
    return await BoardRepository(db).ensure_by_slug(
        "columns", title="专栏", description="专栏连载"
    )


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
    """发布专栏连载：落统一内容表（``content_type='column_post'``）并返回投影。

    专栏连载的唯一权威存储；``board_id`` 取专栏归属板块，未挂板块回落 ``columns``
    兜底板块。与 ``create_item`` 一样执行板块发言准入（板块存在/禁言/认证/日限发）。
    """
    from app.modules.content.service import _excerpt_of, check_post_allowed

    if not await columns_port.column_exists(db, column_id):
        raise BizError(ContentErr.COLUMN_NOT_FOUND)
    board_id = await columns_port.column_board_id(db, column_id)
    if board_id is None:
        board_id = await _ensure_column_board(db)
    await check_post_allowed(db, board_id, author_id)

    item = ContentItem(
        content_type="column_post",
        board_id=board_id,
        author_id=author_id,
        column_id=column_id,
        title=title,
        excerpt=_excerpt_of(content),
        content=content,
        summary=summary,
        cover=cover_image,
        tags="[]",
        status="published",
        published_at=now_iso(),
    )
    await ContentItemRepository(db).add(item)
    await enqueue_content_event(db, item)
    await bump_collection_version("content")
    post_created_total.labels("column_post").inc()
    return column_post_view(item)


async def require_content_item(db: AsyncSession, item_id: uuid.UUID) -> None:
    """断言内容项存在且未软删（评论读写前的前置检查）。"""
    await ContentItemRepository(db).get_or_raise(item_id, ContentErr.CONTENT_NOT_FOUND)


async def lock_content_item(db: AsyncSession, item_id: uuid.UUID) -> uuid.UUID | None:
    """锁住内容项行并断言存在，返回作者 id（无作者为 ``None``）。"""
    return await ContentItemRepository(db).lock_active(item_id)


async def bump_comment_count(db: AsyncSession, item_id: uuid.UUID, delta: int) -> int:
    """帖子评论数写穿加减（``reconcile_counts`` 的在线一侧）。"""
    return await bump_content_counter(db, item_id, "comment_count", delta)


async def ensure_board(db: AsyncSession, slug: str) -> uuid.UUID:
    """按 slug 取板块 id，不存在则原子创建（博客发布等跨域路径用）。"""
    return await BoardRepository(db).ensure_by_slug(slug)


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
    """把博客发布产物落成一条 ``content_items``（content_type=blog_post）。"""
    from app.modules.content.service import publish_blog_item as _publish_blog_item

    return await _publish_blog_item(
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
