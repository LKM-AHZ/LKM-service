"""columns 域的检索投影：search 模块统一 ``/search`` 的 ``column`` 分支。

与 ``content.search_api`` 同款口径：给出 ``(id, source, rank, created_at)`` 的
未执行 Select、命中数与按 id 批量回查的投影，search 模块经 ``ports.columns``
取用。仅暴露 ``status=active`` 的专栏，与专栏列表口径一致。

排序权重：标题 2 分 + 描述/作者名/slug/标签 1 分，其余交给 ``created_at``。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any, cast

from sqlalchemy import case, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from app.modules.columns.column_models import ColumnStatus
from app.modules.columns.models import Column

#: ILIKE 子串匹配的转义字符（与 content 检索投影一致）。
_LIKE_ESCAPE = "\\"


def _like_pattern(term: str) -> str:
    escaped = (
        term.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("%", f"{_LIKE_ESCAPE}%")
        .replace("_", f"{_LIKE_ESCAPE}_")
    )
    return f"%{escaped}%"


def _conditions(term: str) -> list[Any]:
    pattern = _like_pattern(term)
    # tags/badges 是 "[]" 形式的 JSON 文本列，直接子串匹配。
    return [
        Column.status == ColumnStatus.ACTIVE,
        or_(
            Column.title.ilike(pattern, escape=_LIKE_ESCAPE),
            Column.description.ilike(pattern, escape=_LIKE_ESCAPE),
            Column.slug.ilike(pattern, escape=_LIKE_ESCAPE),
            Column.author_name.ilike(pattern, escape=_LIKE_ESCAPE),
            Column.tags.ilike(pattern, escape=_LIKE_ESCAPE),
        ),
    ]


def search_select(term: str) -> Select[uuid.UUID, str, Any, datetime.datetime]:
    """专栏侧检索分支：``(id, source, rank, created_at)``，供 search 直接分页。"""
    pattern = _like_pattern(term)
    rank = case(
        (Column.title.ilike(pattern, escape=_LIKE_ESCAPE), 2),
        else_=0,
    ) + case(
        (
            or_(
                Column.description.ilike(pattern, escape=_LIKE_ESCAPE),
                Column.author_name.ilike(pattern, escape=_LIKE_ESCAPE),
                Column.tags.ilike(pattern, escape=_LIKE_ESCAPE),
            ),
            1,
        ),
        else_=0,
    )
    return select(
        Column.id.label("id"),
        literal("column").label("source"),
        rank.label("rank"),
        Column.created_at.label("created_at"),
    ).where(*cast(Any, _conditions(term)))


async def count_matching(db: AsyncSession, term: str) -> int:
    return int(
        await db.scalar(
            select(func.count()).select_from(Column).where(*cast(Any, _conditions(term)))
        )
        or 0
    )


def select_rows_by_ids(ids: list[uuid.UUID]) -> Select:
    """按 id 批量取活跃专栏（权威回查口径同源）。"""
    return select(Column).where(
        Column.id.in_(ids), Column.status == ColumnStatus.ACTIVE
    )


def featured_rows(*, limit: int = 10) -> Select:
    """优秀专栏榜：活跃专栏按 关注数 → 点赞数 → 创建时间 排序的一窗。

    统一 ``/search/featured-columns`` 的唯一事实源——客户端不再对专栏列表做本地排序。
    """
    return (
        select(Column)
        .where(Column.status == ColumnStatus.ACTIVE)
        .order_by(
            Column.follower_count.desc(),
            Column.like_count.desc(),
            Column.created_at.desc(),
            Column.id.desc(),
        )
        .limit(limit)
    )
