"""专栏（columns）域仓储：专栏与申请。

连载已收敛进 ``content_items``，其读写不在本域仓储（经 ``app.ports.content``）。
"""

from __future__ import annotations

import uuid

from app.db.repository import AsyncRepository
from app.modules.columns.models import Column, ColumnApplication


class ColumnRepository(AsyncRepository[Column]):
    model = Column

    async def get_by_slug(self, slug: str) -> Column | None:
        return await self.get_one(Column.slug == slug)

    async def get_by_application(self, application_id: uuid.UUID) -> Column | None:
        return await self.get_one(Column.application_id == application_id)

    async def list_titles(self, column_ids: set[uuid.UUID]) -> list[Column]:
        if not column_ids:
            return []
        return await self.get_many(Column.id.in_(column_ids))

    async def list_page(
        self,
        *,
        offset: int | None = None,
        limit: int | None = None,
        status: str | None = None,
    ) -> list[Column]:
        """``status`` 给定时只取该状态（公开读口把可见性下推到 SQL，避免分页后再过滤）。"""
        conditions = [Column.status == status] if status is not None else []
        return await self.get_many(
            *conditions, order_by=Column.id.desc(), offset=offset, limit=limit
        )


class ColumnApplicationRepository(AsyncRepository[ColumnApplication]):
    model = ColumnApplication

    async def list_page(
        self,
        *,
        offset: int | None = None,
        limit: int | None = None,
        status: str | None = None,
    ) -> list[ColumnApplication]:
        conditions = (ColumnApplication.status == status,) if status is not None else ()
        return await self.get_many(
            *conditions,
            order_by=ColumnApplication.id.desc(),
            offset=offset,
            limit=limit,
        )

    async def list_for_user(self, user_id: uuid.UUID) -> list[ColumnApplication]:
        """申请人视角：本人全部申请，最新在前（id 为 uuid7，单调递增近似时间序）。"""
        return await self.get_many(
            ColumnApplication.user_id == user_id,
            order_by=ColumnApplication.id.desc(),
        )

    async def has_pending(self, user_id: uuid.UUID) -> bool:
        return await self.exists(
            ColumnApplication.user_id == user_id,
            ColumnApplication.status == "pending",
        )

    async def latest_rejected(self, user_id: uuid.UUID) -> ColumnApplication | None:
        """该用户最近一次被拒的申请（冷却期按它的 reviewed_at 算）。"""
        return await self.get_one(
            ColumnApplication.user_id == user_id,
            ColumnApplication.status == "rejected",
            order_by=ColumnApplication.reviewed_at.desc(),
        )
