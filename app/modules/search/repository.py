"""检索仓储：只做跨域合并与分页，不持有任何业务域模型。

内容与文件的检索分支、索引文档与可见性口径分别由 ``content.search_api`` /
``files.search_api`` 提供，本模块只经 ``core.ports`` 取用——search 因此不认识任何 ORM。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.ports import columns as columns_port
from app.ports import content as content_port
from app.ports import files as files_port
from app.ports import projects as projects_port

#: 目录型检索（board/project/column）→ 各域检索分支的取法。
_DIRECTORY_BRANCHES = {
    "board": lambda term: content_port.board_search_select(term),
    "project": lambda term: projects_port.search_select(term),
    "column": lambda term: columns_port.search_select(term),
}

#: 目录型检索 → 按 id 批量权威回查的取法。
_DIRECTORY_BACKFILL = {
    "board": content_port.select_board_rows_by_ids,
    "project": projects_port.select_rows_by_ids,
    "column": columns_port.select_rows_by_ids,
}


class SearchRepository:
    """跨域检索的组合层（DB 路径）。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def search_with_files(
        self,
        *,
        term: str,
        offset: int,
        limit: int,
        content_type: str | None = None,
    ) -> tuple[int, list[tuple[uuid.UUID, str]]]:
        """公开文件与已发布内容在数据库内合并排序、分页。"""
        content = content_port.search_select(term, content_type)
        files = files_port.search_select(term)
        combined = (
            files.subquery()
            if content_type == "library_file"
            else union_all(content, files).subquery()
        )
        total = await self.db.scalar(select(func.count()).select_from(combined))
        rows = (
            await self.db.execute(
                select(combined.c.id, combined.c.source)
                .order_by(
                    combined.c.rank.desc().nulls_last(),
                    combined.c.created_at.desc(),
                    combined.c.id.desc(),
                )
                .offset(offset)
                .limit(limit)
            )
        ).all()
        return int(total or 0), [(row.id, row.source) for row in rows]

    async def search_directory(
        self,
        *,
        term: str,
        kind: str,
        offset: int,
        limit: int,
    ) -> tuple[int, list[uuid.UUID]]:
        """目录型（board/project/column）单域检索：排序、分页。"""
        combined = _DIRECTORY_BRANCHES[kind](term).subquery()
        total = await self.db.scalar(select(func.count()).select_from(combined))
        rows = (
            await self.db.execute(
                select(combined.c.id)
                .order_by(
                    combined.c.rank.desc().nulls_last(),
                    combined.c.created_at.desc(),
                    combined.c.id.desc(),
                )
                .offset(offset)
                .limit(limit)
            )
        ).all()
        return int(total or 0), [row.id for row in rows]

    async def directory_rows_by_ids(self, kind: str, ids: list[uuid.UUID]) -> list[Any]:
        """目录型命中后的权威回查（可见性口径与列表页同源）。"""
        if not ids:
            return []
        result = await self.db.execute(_DIRECTORY_BACKFILL[kind](ids))
        return list(result.scalars().all())

    async def public_files_by_ids(self, ids: Sequence[uuid.UUID]) -> list[Any]:
        """按 id 批量取公开文件（引擎命中后的权威回填）。"""
        if not ids:
            return []
        result = await self.db.execute(files_port.select_public_by_ids(list(ids)))
        return list(result.scalars().all())

    async def list_published_by_ids(self, ids: Sequence[uuid.UUID]) -> list[Any]:
        """按 id 批量取**已发布**内容（引擎命中后的权威回填）。"""
        if not ids:
            return []
        result = await self.db.execute(content_port.select_published_by_ids(list(ids)))
        return list(result.scalars().all())

    async def count_matching(
        self, *, term: str, content_type: str | None = None
    ) -> int:
        return await content_port.search_count(self.db, term, content_type)

    async def list_matching(
        self,
        *,
        term: str,
        content_type: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> list[Any]:
        """PG 路径的命中行。"""
        stmt = content_port.select_matching(
            term, content_type, offset=offset, limit=limit
        )
        return list((await self.db.execute(stmt)).scalars().all())

    # ———————— 聚合计数（缺口 4：九类切换条 counts）————————

    async def content_type_counts(self, term: str) -> dict[str, int]:
        """各内容类型命中数（content 域一条 GROUP BY）。"""
        return await content_port.search_type_counts(self.db, term)

    async def count_files_matching(self, term: str) -> int:
        """公开文件命中数（复用 files 检索投影做子查询计数）。"""
        subq = files_port.search_select(term).subquery()
        return int(
            await self.db.scalar(select(func.count()).select_from(subq)) or 0
        )

    async def count_board_matching(self, term: str) -> int:
        return await content_port.board_search_count(self.db, term)

    async def count_project_matching(self, term: str) -> int:
        return await projects_port.search_count(self.db, term)

    async def count_column_matching(self, term: str) -> int:
        return await columns_port.search_count(self.db, term)

    # ———————— 标签检索与统计（缺口 3）————————

    async def list_by_tag(
        self,
        *,
        tag: str,
        content_type: str | None,
        offset: int,
        limit: int,
    ) -> list[Any]:
        stmt = content_port.tag_rows_select(
            tag, content_type, offset=offset, limit=limit
        )
        return list((await self.db.execute(stmt)).scalars().all())

    async def count_by_tag(self, *, tag: str, content_type: str | None) -> int:
        return await content_port.tag_count(self.db, tag, content_type)

    async def tag_cooccurrence(self, *, tag: str, sample_limit: int) -> list[str]:
        """持有该标签内容的 tags JSON 原文样本（共现统计的输入）。"""
        return await content_port.tag_cooccurrence_rows(
            self.db, tag, limit=sample_limit
        )

    async def recent_tag_samples(self, *, limit: int) -> list[str]:
        """近期 tags JSON 原文样本（搜索联想的标签候选源）。"""
        return await content_port.recent_tag_samples(self.db, limit=limit)

    # ———————— 榜单投影（缺口 5 剩余）————————

    async def premium_rows(self, *, days: int | None, limit: int) -> list[Any]:
        stmt = content_port.premium_rows_select(days, limit=limit)
        return list((await self.db.execute(stmt)).scalars().all())

    async def recommend_rows(
        self, *, board_ids: list[uuid.UUID], limit: int
    ) -> list[Any]:
        stmt = content_port.recommend_rows_select(board_ids, limit=limit)
        return list((await self.db.execute(stmt)).scalars().all())

    async def active_authors(self, *, days: int, limit: int) -> list[Any]:
        stmt = content_port.active_authors_select(days, limit=limit)
        return list((await self.db.execute(stmt)).all())

    async def featured_column_rows(self, *, limit: int) -> list[Any]:
        stmt = columns_port.featured_rows(limit=limit)
        return list((await self.db.execute(stmt)).scalars().all())
