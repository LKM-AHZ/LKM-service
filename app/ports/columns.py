"""columns 域端口：待审队列、专栏标题投影、存在性判定与时间线源。

步骤 9 切片 3 把专栏拆成独立域后，content 侧原先直接读 ``columns`` / ``column_posts``
的四处置都改走这里。读口返回**投影**（标量、字典、未执行的 Select），不把 ORM 实例交给
调用方——这里没有跨域可变行。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ports.registry import get


async def pending_column_applications(db: AsyncSession) -> tuple[int, Any]:
    """待审专栏申请：``(数量, 最早提交时间)``。"""
    return await get("columns_api").pending_column_applications(db)


async def count_for_user(db: AsyncSession, user_id: uuid.UUID) -> int:
    """用户拥有的专栏数（配额统计用）。"""
    return await get("columns_api").count_for_user(db, user_id)


async def column_titles(
    db: AsyncSession, column_ids: set[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """批量取专栏标题（内容项展示 ``column_title`` 用）。"""
    return await get("columns_api").column_titles(db, column_ids)


async def column_board_ids(
    db: AsyncSession, column_ids: set[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID | None]:
    """批量取专栏的板块归属（未归属为 ``None``）；feed 归一化 ``FeedItem.board_id`` 用。"""
    return await get("columns_api").column_board_ids(db, column_ids)


async def column_board_id(db: AsyncSession, column_id: uuid.UUID) -> uuid.UUID | None:
    """专栏的板块归属（未归属/不存在返回 None）；content 落 column_post 时用。"""
    return await get("columns_api").column_board_id(db, column_id)


async def column_exists(db: AsyncSession, column_id: uuid.UUID) -> bool:
    """专栏是否存在（content 建 column_post 前的前置校验）。"""
    return await get("columns_api").column_exists(db, column_id)


async def column_owner_id(db: AsyncSession, column_id: uuid.UUID) -> uuid.UUID | None:
    """专栏属主 id（不存在返回 None）；供调用方做对象级权限判定。"""
    return await get("columns_api").column_owner_id(db, column_id)


async def create_post_application(
    db: AsyncSession,
    *,
    column_id: uuid.UUID,
    post_id: uuid.UUID,
    account_id: uuid.UUID,
    note: str | None,
) -> Any:
    """落一条文章投稿申请（columnMode=apply）；由 posts 域在发布/更新时调用。"""
    return await get("columns_api").create_post_application(
        db,
        column_id=column_id,
        post_id=post_id,
        account_id=account_id,
        note=note,
    )


def select_feed_source(
    *,
    author_ids: Any,
    board_ids: Any,
    before_time: Any,
    before_id: Any,
    after_time: Any,
    after_id: Any,
    limit: int,
) -> Any:
    """已发布专栏连载的按游标一窗（未执行）。"""
    return get("columns_api").select_feed_source(
        author_ids=author_ids,
        board_ids=board_ids,
        before_time=before_time,
        before_id=before_id,
        after_time=after_time,
        after_id=after_id,
        limit=limit,
    )


# ———————— 专栏检索投影（统一 /search 的 column 分支）————————


def search_select(term: str) -> Any:
    """专栏检索分支（未执行）：``(id, source, rank, created_at)``。"""
    return get("columns_api").search_select(term)


async def search_count(db: AsyncSession, term: str) -> int:
    """专栏命中数。"""
    return await get("columns_api").search_count(db, term)


def select_rows_by_ids(ids: list[uuid.UUID]) -> Any:
    """按 id 批量取活跃专栏（未执行）。"""
    return get("columns_api").select_rows_by_ids(ids)


def featured_rows(*, limit: int) -> Any:
    """优秀专栏榜行（未执行）：关注数 → 点赞数 → 创建时间。"""
    return get("columns_api").featured_rows(limit=limit)
