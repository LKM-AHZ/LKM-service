"""projects 域的检索投影：search 模块统一 ``/search`` 的 ``project`` 分支。

与 ``content.search_api`` 同款口径：本文件给出 ``(id, source, rank, created_at)``
的未执行 Select 与命中数、按 id 批量回查的投影，search 模块经 ``ports.projects``
取用，不认识任何 ORM。仅暴露 ``status=active`` 的项目（归档项目不进检索面）。

排序权重：标题命中 2 分 + 摘要/描述/标签命中 1 分（ILIKE 子串命中即得分，
中文 2 字词在 trigram 限制下也可靠命中），其余交给 ``created_at`` 新近度。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any, cast

from sqlalchemy import String, case, func, literal, or_, select
from sqlalchemy import cast as sa_cast
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from app.modules.projects.models import Project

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
    # tags 是 JSON 数组列，转文本后做子串匹配即可（精确标签过滤由列表页承担）。
    tag_text = sa_cast(Project.tags, String)
    return [
        Project.status == "active",
        or_(
            Project.title.ilike(pattern, escape=_LIKE_ESCAPE),
            Project.summary.ilike(pattern, escape=_LIKE_ESCAPE),
            Project.description.ilike(pattern, escape=_LIKE_ESCAPE),
            tag_text.ilike(pattern, escape=_LIKE_ESCAPE),
        ),
    ]


def search_select(term: str) -> Select[uuid.UUID, str, Any, datetime.datetime]:
    """项目侧检索分支：``(id, source, rank, created_at)``，供 search 直接分页。"""
    pattern = _like_pattern(term)
    rank = case(
        (Project.title.ilike(pattern, escape=_LIKE_ESCAPE), 2),
        else_=0,
    ) + case(
        (
            or_(
                Project.summary.ilike(pattern, escape=_LIKE_ESCAPE),
                Project.description.ilike(pattern, escape=_LIKE_ESCAPE),
                sa_cast(Project.tags, String).ilike(pattern, escape=_LIKE_ESCAPE),
            ),
            1,
        ),
        else_=0,
    )
    return select(
        Project.id.label("id"),
        literal("project").label("source"),
        rank.label("rank"),
        Project.created_at.label("created_at"),
    ).where(*cast(Any, _conditions(term)))


async def count_matching(db: AsyncSession, term: str) -> int:
    return int(
        await db.scalar(select(func.count()).select_from(Project).where(*cast(Any, _conditions(term))))
        or 0
    )


def select_rows_by_ids(ids: list[uuid.UUID]) -> Select:
    """按 id 批量取活跃项目（引擎命中后的权威回查口径同源）。"""
    return select(Project).where(Project.id.in_(ids), Project.status == "active")
