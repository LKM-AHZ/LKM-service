import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import ApiResp, ListData
from app.contracts import CurrentUser
from app.contracts.content import ContentItemInfo
from app.db.session import get_read_session, get_session
from app.err import respond
from app.modules.blog.schemas import (
    BlogCommentCreate,
    BlogCommentInfo,
    BlogFileInfo,
    BlogRevisionDetail,
    BlogRevisionInfo,
    BlogSeriesCreate,
    BlogSeriesInfo,
    BlogSeriesUpdate,
    BlogStarStatus,
    SeriesFileRestore,
    SeriesFileWrite,
    SeriesPublish,
)
from app.modules.blog.service import (
    create_comment,
    create_series,
    delete_comment,
    delete_series,
    get_file_revision,
    get_owned_file,
    list_comments,
    list_file_revisions,
    publish_series_file,
    restore_file_revision,
    toggle_star,
    update_series,
    write_series_file,
)
from app.ports import content as content_port
from app.ports.authz import get_current_user

router = APIRouter(prefix="/blog", tags=["blog"])


# ---- Series ----


@router.post("/series", response_model=ApiResp[BlogSeriesInfo])
@respond
async def create_blog_series(
    info: BlogSeriesCreate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> BlogSeriesInfo:
    return await create_series(db, cur.id, info)


@router.put("/series/{series_id}", response_model=ApiResp[BlogSeriesInfo])
@respond
async def update_blog_series(
    series_id: uuid.UUID,
    info: BlogSeriesUpdate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> BlogSeriesInfo:
    return await update_series(db, series_id, cur.id, info)


@router.delete("/series/{series_id}")
@respond
async def delete_blog_series(
    series_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await delete_series(db, series_id, cur.id)
    return None


# ---- Files ----


@router.put(
    "/series/{series_id}/files/{filepath:path}",
    response_model=ApiResp[BlogFileInfo],
)
@respond
async def put_blog_file(
    series_id: uuid.UUID,
    filepath: str,
    body: SeriesFileWrite,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> BlogFileInfo:
    return await write_series_file(
        db,
        series_id,
        cur.id,
        filepath,
        body.content,
        body.message,
        base_version=body.base_version,
    )


@router.get(
    "/series/{series_id}/files/{filepath:path}",
    response_model=ApiResp[BlogFileInfo],
)
@respond
async def read_owned_blog_file(
    series_id: uuid.UUID,
    filepath: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> BlogFileInfo:
    return await get_owned_file(db, series_id, cur.id, filepath)


@router.get(
    "/series/{series_id}/revisions", response_model=ApiResp[ListData[BlogRevisionInfo]]
)
@respond
async def blog_file_revisions(
    series_id: uuid.UUID,
    filepath: str = Query(min_length=1, max_length=500),
    before_version: int | None = Query(default=None, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return {
        "items": await list_file_revisions(
            db, series_id, cur.id, filepath, before=before_version, limit=limit
        )
    }


@router.get(
    "/series/{series_id}/revisions/{version}",
    response_model=ApiResp[BlogRevisionDetail],
)
@respond
async def blog_file_revision(
    series_id: uuid.UUID,
    version: int,
    filepath: str = Query(min_length=1, max_length=500),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> BlogRevisionDetail:
    return await get_file_revision(db, series_id, cur.id, filepath, version)


@router.post("/series/{series_id}/restore", response_model=ApiResp[BlogFileInfo])
@respond
async def restore_blog_file(
    series_id: uuid.UUID,
    body: SeriesFileRestore,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> BlogFileInfo:
    return await restore_file_revision(
        db, series_id, cur.id, body.filepath, body.version, body.base_version
    )


@router.post("/series/{series_id}/publish", response_model=ApiResp[ContentItemInfo])
@respond
async def publish_series_file_endpoint(
    series_id: uuid.UUID,
    body: SeriesPublish,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> ContentItemInfo:
    content_id = await publish_series_file(
        db,
        series_id,
        cur.id,
        body.filepath,
        body.override,
        base_version=body.base_version,
    )
    return await content_port.get_item_info(db, content_id)


# ---- Stars ----


@router.post("/series/{series_id}/star", response_model=ApiResp[BlogStarStatus])
@respond
async def star_blog_series(
    series_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> BlogStarStatus:
    return await toggle_star(db, series_id, cur.id)


# ---- Comments ----


@router.get(
    "/series/{series_id}/comments",
    response_model=ApiResp[ListData[BlogCommentInfo]],
)
@respond
async def list_blog_comments(
    series_id: uuid.UUID,
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return {"items": await list_comments(db, series_id)}


@router.post(
    "/series/{series_id}/comments",
    response_model=ApiResp[BlogCommentInfo],
)
@respond
async def create_blog_comment(
    series_id: uuid.UUID,
    info: BlogCommentCreate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> BlogCommentInfo:
    return await create_comment(db, series_id, cur.id, info)


@router.delete("/series/{series_id}/comments/{comment_id}")
@respond
async def delete_blog_comment(
    series_id: uuid.UUID,
    comment_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await delete_comment(db, series_id, comment_id, cur.id)
    return None
