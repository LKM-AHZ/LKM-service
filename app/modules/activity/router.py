"""桌面 ``/pulsar/*`` 兼容面：在线会话、播放记录、清单/收藏、目录、评价、Bangumi。

路径与请求/响应形状以 ``LKM-desktop/lib/activity/pulsar_pod.dart`` 为准；裸 JSON，
不做 ApiResp 信封。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import CurrentUser
from app.db.session import get_read_session, get_session
from app.err import BizError, CommonErr
from app.modules.activity import service
from app.modules.activity.schemas import (
    BangumiConnectIn,
    BangumiPatch,
    CollectionIn,
    CollectionItemIn,
    CollectionItemPatch,
    CollectionPatch,
    EndSessionIn,
    FavouriteIn,
    NowPlayingIn,
    ReviewIn,
    ScrobblesIn,
)
from app.ports.authz import get_current_user

router = APIRouter(prefix="/pulsar", tags=["activity"])


async def _account_id(db: AsyncSession, identifier: str) -> uuid.UUID:
    snap = await service.resolve_account(db, identifier)
    if snap is None:
        raise BizError(CommonErr.NOT_FOUND, "account not found")
    return snap.user_id


# ── 用户读面 ────────────────────────────────────────────────────────────
@router.get("/users/{identifier}/now-playing")
async def user_now_playing(
    identifier: str,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    account_id = await _account_id(db, identifier)
    return await service.list_now_playing(db, account_id)


@router.get("/users/{identifier}/stats")
async def user_stats(
    identifier: str,
    domain: str | None = Query(default=None, max_length=32),
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    account_id = await _account_id(db, identifier)
    return await service.stats(db, account_id, domain=domain or None)


@router.get("/users/{identifier}/history")
async def user_history(
    identifier: str,
    domain: str | None = Query(default=None, max_length=32),
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    account_id = await _account_id(db, identifier)
    return await service.list_scrobbles(
        db, account_id, domain=domain or None, offset=offset, take=take
    )


# ── 在线会话写面 ────────────────────────────────────────────────────────
@router.post("/sessions/now-playing")
async def set_now_playing(
    payload: NowPlayingIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.upsert_now_playing(db, cur.id, payload)


@router.post("/sessions/end")
async def end_now_playing(
    payload: EndSessionIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.end_now_playing(db, cur.id, payload.manual_id)
    return {}


@router.post("/scrobbles")
async def add_scrobbles(
    payload: ScrobblesIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.add_scrobbles(db, cur.id, payload.scrobbles)
    return {}


# ── 收藏 / 清单 ─────────────────────────────────────────────────────────
@router.get("/collections")
async def list_collections(
    domain: str | None = Query(default=None, max_length=32),
    kind: str | None = Query(default=None, max_length=32),
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=50, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    return await service.list_collections(
        db,
        cur.id,
        domain=domain or None,
        kind=kind or None,
        offset=offset,
        take=take,
    )


@router.post("/collections")
async def create_collection(
    payload: CollectionIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.create_collection(db, cur.id, payload)


# 必须排在 /collections/{collection_id} 之前，避免 "favourites" 被当成 uuid。
@router.get("/collections/favourites")
async def list_favourites(
    domain: str = Query(default="music", max_length=32),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    items = await service.list_favourites(db, cur.id, domain)
    return {"items": items}


@router.put("/collections/favourites")
async def set_favourite(
    payload: FavouriteIn,
    domain: str = Query(default="music", max_length=32),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.set_favourite(db, cur.id, domain, payload)


@router.delete("/collections/favourites/{catalog_id}")
async def unset_favourite(
    catalog_id: str,
    domain: str = Query(default="music", max_length=32),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.unset_favourite(db, cur.id, domain, catalog_id)
    return {}


@router.get("/collections/{collection_id}")
async def get_collection(
    collection_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return await service.get_collection(db, cur.id, collection_id)


@router.put("/collections/{collection_id}")
async def update_collection(
    collection_id: uuid.UUID,
    payload: CollectionPatch,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.update_collection(
        db, cur.id, collection_id, payload
    )


@router.delete("/collections/{collection_id}")
async def delete_collection(
    collection_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.delete_collection(db, cur.id, collection_id)
    return {}


@router.post("/collections/{collection_id}/items")
async def add_collection_item(
    collection_id: uuid.UUID,
    payload: CollectionItemIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.add_collection_item(
        db, cur.id, collection_id, payload
    )


@router.patch("/collections/{collection_id}/items/{item_id}")
async def patch_collection_item(
    collection_id: uuid.UUID,
    item_id: uuid.UUID,
    payload: CollectionItemPatch,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.patch_collection_item(
        db, cur.id, collection_id, item_id, payload
    )


@router.delete("/collections/{collection_id}/items/{item_id}")
async def remove_collection_item(
    collection_id: uuid.UUID,
    item_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.remove_collection_item(db, cur.id, collection_id, item_id)
    return {}


# ── 目录 / 元数据 ───────────────────────────────────────────────────────
@router.get("/catalog")
async def search_catalog(
    q: str = Query(min_length=1, max_length=200),
    domain: str | None = Query(default=None, max_length=32),
    take: int = Query(default=20, ge=1, le=100),
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    return await service.search_catalog(
        db, q, domain=domain or None, take=take
    )


@router.get("/catalog/{catalog_id}")
async def get_catalog_item(
    catalog_id: str,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return await service.get_catalog_item(db, catalog_id)


@router.get("/metadata/search")
async def search_metadata(
    q: str = Query(min_length=1, max_length=200),
    domain: str | None = Query(default=None, max_length=32),
    take: int = Query(default=20, ge=1, le=100),
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    return await service.search_catalog(
        db, q, domain=domain or None, take=take
    )


# ── 评价 ────────────────────────────────────────────────────────────────
@router.get("/reviews")
async def list_reviews(
    catalog_id: str = Query(min_length=1, max_length=64),
    friends_only: bool = Query(default=False),
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=30, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    return await service.list_reviews(
        db,
        cur.id,
        catalog_id=catalog_id,
        friends_only=friends_only,
        offset=offset,
        take=take,
    )


@router.get("/reviews/stats")
async def review_stats(
    catalog_id: str = Query(min_length=1, max_length=64),
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return await service.review_stats(db, catalog_id)


@router.get("/reviews/me")
async def get_my_review(
    catalog_id: str = Query(min_length=1, max_length=64),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return await service.get_my_review(db, cur.id, catalog_id)


@router.put("/reviews")
async def set_review(
    payload: ReviewIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.set_review(db, cur.id, payload)


@router.delete("/reviews/{review_id}")
async def delete_review(
    review_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.delete_review(db, cur.id, review_id)
    return {}


# ── Bangumi ─────────────────────────────────────────────────────────────
@router.get("/bangumi/connection")
async def get_bangumi(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return await service.get_bangumi(db, cur.id)


@router.patch("/bangumi/connection")
async def patch_bangumi(
    payload: BangumiPatch,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.patch_bangumi(db, cur.id, payload)


@router.post("/bangumi/sync")
async def sync_bangumi(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.sync_bangumi(db, cur.id)


@router.post("/bangumi/connection")
async def connect_bangumi(
    payload: BangumiConnectIn, cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    from app.modules.activity.bangumi import connect

    return await connect(db, cur.id, payload.access_token.get_secret_value())


@router.delete("/bangumi/connection")
async def disconnect_bangumi(
    cur: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    from app.modules.activity.models import ActivityBangumiConnection

    row = await db.get(ActivityBangumiConnection, cur.id)
    if row is not None:
        row.access_token_encrypted = None
        row.linked = False
        row.last_error = None
    return {}
