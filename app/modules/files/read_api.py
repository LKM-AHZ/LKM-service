"""files 域对外只读 API（``core.ports.files`` 的实现去处）。

只提供计数与待办聚合，不把 ``LibraryFile`` 实例交给调用方。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.files.models import FileStatus, LibraryFile


async def count_files(db: AsyncSession, status: str | None = None) -> int:
    """文件总数；给 ``status`` 时只计该状态。"""
    stmt = select(func.count(LibraryFile.id)).where(LibraryFile.chat_room_id.is_(None))
    if status is not None:
        stmt = stmt.where(LibraryFile.status == status)
    return int(await db.scalar(stmt) or 0)


async def count_for_user(db: AsyncSession, user_id: uuid.UUID) -> int:
    """用户未删除的文件数（配额统计用）。"""
    stmt = select(func.count(LibraryFile.id)).where(
        LibraryFile.uploader_id == user_id,
        LibraryFile.status != FileStatus.DELETED,
    )
    return int(await db.scalar(stmt) or 0)


async def pending_files(
    db: AsyncSession,
) -> tuple[int, datetime.datetime | None]:
    """待审文件：``(数量, 最早提交时间)``。"""
    row: Any = (
        await db.execute(
            select(func.count(LibraryFile.id), func.min(LibraryFile.created_at)).where(
                LibraryFile.status == FileStatus.PENDING
            )
        )
    ).one()
    return int(row[0]), row[1]


async def file_refs(db: AsyncSession, file_ids: Any) -> dict[str, dict[str, Any]]:
    """按 id 批量取 ``SnCloudFileReference`` 形状的只读元数据。

    兼容面（``/sphere/posts``、``/stargate/accounts``）必须回帖子附件/图标需要的
    MIME 与尺寸：SDK 依 ``mime_type`` 决定图片/视频/文件卡片，缺省会全部退化成
    通用文件。只回普通 dict，且忽略非法 id。
    """
    ids: set[uuid.UUID] = set()
    for raw in file_ids:
        try:
            ids.add(raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw)))
        except (AttributeError, TypeError, ValueError):
            continue
    if not ids:
        return {}
    rows = (await db.scalars(select(LibraryFile).where(LibraryFile.id.in_(ids)))).all()
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        out[str(row.id)] = {
            "id": str(row.id),
            "name": row.original_name,
            "mime_type": row.mime_type,
            "size": row.size,
            "hash": row.sha3_hash or "",
            "file_meta": row.media_meta or {},
            "user_meta": (row.media_meta or {}).get("user_meta", {}),
            "sensitive_marks": (row.media_meta or {}).get("sensitive_marks", []),
            "has_compression": bool((row.media_meta or {}).get("variants")),
            "has_thumbnail": bool((row.media_meta or {}).get("variants")),
            "width": (row.media_meta or {}).get("width"),
            "height": (row.media_meta or {}).get("height"),
            "blurhash": (row.media_meta or {}).get("blurhash"),
            "usage": row.category_id or None,
            "application_type": row.mime_type.split("/", 1)[0],
        }
    return out


async def public_app_files(db: AsyncSession, file_ids: Any) -> dict[str, Any]:
    from app.err import BizError, CommonErr

    ids = set(file_ids)
    if not ids:
        return {}
    visible = set(
        (
            await db.scalars(
                select(LibraryFile.id).where(
                    LibraryFile.id.in_(ids),
                    LibraryFile.status == FileStatus.APPROVED,
                    LibraryFile.classification == "public",
                    LibraryFile.chat_room_id.is_(None),
                    LibraryFile.mime_type.like("image/%"),
                )
            )
        ).all()
    )
    if visible != ids:
        raise BizError(
            CommonErr.INVALID_INPUT,
            "application artwork must be approved public images",
        )
    refs = await file_refs(db, ids)
    rows = (await db.scalars(select(LibraryFile).where(LibraryFile.id.in_(ids)))).all()
    for row in rows:
        value = refs[str(row.id)]
        value.update(
            account_id=str(row.uploader_id),
            description=row.description,
            indexed=True,
            is_folder=False,
            is_marked_recycle=False,
            object_id=str(row.id),
            parent_id=None,
            resource_identifier=str(row.id),
            storage_id=None,
            storage_url=None,
            permission_status=None,
            uploaded_at=row.created_at,
            expired_at=None,
            created_at=row.created_at,
            updated_at=row.created_at,
            deleted_at=None,
            object=dict(
                id=str(row.id),
                size=row.size,
                meta=row.media_meta or {},
                mime_type=row.mime_type,
                hash=row.sha3_hash,
                has_compression=value["has_compression"],
                has_thumbnail=value["has_thumbnail"],
                file_replicas=[],
                created_at=row.created_at,
                updated_at=row.created_at,
                deleted_at=None,
            ),
        )
    return refs
