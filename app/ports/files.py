"""files 域只读端口：文件计数与待审聚合。

后台概览与审核摘要只关心计数，不需要 ``LibraryFile`` 实例；状态枚举与「待审」
口径属 files 域，故收进端口。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ports.registry import get


async def count_files(db: AsyncSession, status: str | None = None) -> int:
    """文件总数；给 ``status`` 时只计该状态。"""
    return await get("files_read").count_files(db, status)


async def count_for_user(db: AsyncSession, user_id: uuid.UUID) -> int:
    """用户未删除文件数（配额统计用）。"""
    return await get("files_read").count_for_user(db, user_id)


async def pending_files(db: AsyncSession) -> tuple[int, Any]:
    """待审文件：``(数量, 最早提交时间)``。"""
    return await get("files_read").pending_files(db)


async def file_refs(db: AsyncSession, file_ids: Any) -> dict[str, dict[str, Any]]:
    """批量取 Solar ``SnCloudFileReference`` 形状的文件元数据（按 id 索引）。

    帖子附件、发布者图标等跨域出参需要 MIME/尺寸等元数据；只返回普通 dict，
    不把 ``LibraryFile`` 实例交给调用方。
    """
    return await get("files_read").file_refs(db, file_ids)


def search_select(term: str) -> Any:
    """文件侧检索分支：``(id, source, rank, created_at)``，供 search 做 UNION。"""
    return get("files_read").search_select(term)


def select_public_by_ids(ids: list[Any]) -> Any:
    """按 id 批量取公开文件行（未执行）。"""
    return get("files_read").select_public_by_ids(ids)


async def index_doc(db: AsyncSession, file_id: Any) -> Any:
    """可索引则返回索引文档，否则 None。"""
    return await get("files_read").index_doc(db, file_id)


async def index_docs_batch(db: AsyncSession, *, after_id: Any, limit: int) -> Any:
    """按 id 升序取一窗公开文件文档（全量重建索引）。"""
    return await get("files_read").index_docs_batch(db, after_id=after_id, limit=limit)


async def public_app_files(db: AsyncSession, file_ids: Any) -> dict[str, Any]:
    return await get("files_read").public_app_files(db, file_ids)
