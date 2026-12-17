"""活动域服务：在线会话、播放记录、收藏/清单、目录、评价、Bangumi 配置。

所有出参直接是桌面 ``Pulsar*`` 模型的 wire 形状；不做 ApiResp 信封。
"""

from __future__ import annotations

import contextlib
import datetime
import uuid
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import UserSnapshot
from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.modules.activity.models import (
    ActivityBangumiConnection,
    ActivityCatalogItem,
    ActivityCollection,
    ActivityCollectionItem,
    ActivityReview,
    ActivityScrobble,
    ActivitySession,
)
from app.modules.activity.schemas import (
    BangumiPatch,
    CollectionIn,
    CollectionItemIn,
    CollectionItemPatch,
    CollectionPatch,
    FavouriteIn,
    NowPlayingIn,
    ReviewIn,
    ScrobbleIn,
)
from app.ports import snapshot as snapshot_port


# ── 序列化 ──────────────────────────────────────────────────────────────
def catalog_json(row: ActivityCatalogItem | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": str(row.id),
        "domain": row.domain,
        "slug": row.slug,
        "urn": row.urn,
        "provider": row.provider,
        "provider_key": row.provider_key,
        "title": row.title,
        "subtitle": row.subtitle,
        "caption": row.caption,
        "description": row.description,
        "artwork_url": row.artwork_url,
        "banner_url": row.banner_url,
        "duration_seconds": row.duration_seconds,
        "release_date": row.release_date,
    }


def session_json(row: ActivitySession) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "type": row.domain,
        "manual_id": row.manual_id,
        "title": row.title,
        "subtitle": row.subtitle,
        "caption": row.caption,
        "title_url": None,
        "subtitle_url": None,
        "small_image": row.small_image,
        "large_image": row.large_image or row.artwork_url,
        "meta": row.meta or {},
        "lease_minutes": row.lease_minutes,
        "lease_expires_at": row.lease_expires_at,
        "account_id": str(row.account_id),
        "tags": [],
        "visibility": row.visibility,
        "started_at": row.started_at,
        "ended_at": row.ended_at,
        "catalog_id": row.catalog_id,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "deleted_at": None,
    }


def scrobble_json(
    row: ActivityScrobble, catalog: ActivityCatalogItem | None
) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "account_id": str(row.account_id),
        "catalog_id": row.catalog_id,
        "domain": row.domain,
        "client_name": row.client_name,
        "title": row.title,
        "subtitle": row.subtitle,
        "caption": row.caption,
        "artwork_url": row.artwork_url,
        "listened_seconds": row.listened_seconds,
        "duration_seconds": row.duration_seconds,
        "played_at": row.played_at,
        "meta": row.meta,
        "catalog_item": catalog_json(catalog),
    }


def item_json(
    row: ActivityCollectionItem,
    *,
    domain: str,
    catalog: ActivityCatalogItem | None,
) -> dict[str, Any]:
    display = catalog_json(catalog)
    if display is None and (row.catalog_id or row.title):
        display = {
            "id": row.catalog_id or str(row.id),
            "domain": domain,
            "slug": None,
            "urn": None,
            "provider": "",
            "provider_key": None,
            "title": row.title or "",
            "subtitle": row.subtitle,
            "caption": None,
            "description": None,
            "artwork_url": row.artwork_url,
            "banner_url": None,
            "duration_seconds": 0,
            "release_date": None,
        }
    return {
        "id": str(row.id),
        "collection_id": str(row.collection_id),
        "catalog_id": row.catalog_id,
        "position": row.position,
        "note": row.note,
        "rating": row.rating,
        "status": row.status,
        "progress": row.progress,
        "volume_progress": row.volume_progress,
        "kind": row.kind,
        "catalog_item": display,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def collection_json(
    row: ActivityCollection,
    *,
    items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "account_id": str(row.account_id),
        "domain": row.domain,
        "kind": row.kind,
        "name": row.name,
        "description": row.description,
        "is_public": row.is_public,
        "artwork_url": row.artwork_url,
        "items": items or [],
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def review_json(row: ActivityReview) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "account_id": str(row.account_id),
        "catalog_id": row.catalog_id,
        "rating": row.rating,
        "body": row.body,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def bangumi_json(row: ActivityBangumiConnection | None) -> dict[str, Any]:
    if row is None:
        return {
            "linked": False,
            "configured": False,
            "provider": "bangumi",
            "remote_user_id": "",
            "remote_username": "",
            "nickname": "",
            "avatar_url": "",
            "sync_enabled": True,
            "conflict_policy": "remote",
            "last_synced_at": None,
            "last_error": "",
            "linked_at": None,
            "collections": [],
        }
    return {
        "linked": row.linked,
        "configured": row.linked,
        "provider": row.provider,
        "remote_user_id": row.remote_user_id or "",
        "remote_username": row.remote_username or "",
        "nickname": row.nickname or "",
        "avatar_url": row.avatar_url or "",
        "sync_enabled": row.sync_enabled,
        "conflict_policy": row.conflict_policy,
        "last_synced_at": row.last_synced_at,
        "last_error": row.last_error or "",
        "linked_at": row.linked_at,
        "collections": [],
    }


# ── 标识解析 ────────────────────────────────────────────────────────────
async def resolve_account(
    db: AsyncSession, identifier: str
) -> UserSnapshot | None:
    """``identifier`` 支持用户名或 uuid（桌面两处调用混用）。"""
    try:
        user_id = uuid.UUID(identifier)
    except ValueError:
        user_id = None
    if user_id is not None:
        snap = await snapshot_port.get_user_snapshot(db, user_id=user_id)
        if snap is not None:
            return snap
    return await snapshot_port.get_user_snapshot_by_username(
        db, username=identifier
    )


# ── 在线会话 ────────────────────────────────────────────────────────────
async def _push_presence(db: AsyncSession, account_id: uuid.UUID) -> None:
    """把当前正在播放列表推给好友（fail-open）。"""
    from app.modules.interaction.friends_service import list_friends
    from app.ws.broker import publish_notification

    try:
        friend_ids = await list_friends(db, account_id)
        activities = await list_now_playing(db, account_id)
    except Exception:
        return
    for friend_id in friend_ids:
        await publish_notification(
            friend_id,
            {
                "event": "account.presence.activities.updated",
                "account_id": str(account_id),
                "activities": activities,
            },
        )


async def list_now_playing(
    db: AsyncSession, account_id: uuid.UUID
) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(ActivitySession)
            .where(
                ActivitySession.account_id == account_id,
                ActivitySession.ended_at.is_(None),
                ActivitySession.lease_expires_at > now_iso(),
            )
            .order_by(ActivitySession.started_at.desc())
        )
    ).all()
    return [session_json(row) for row in rows]


async def upsert_now_playing(
    db: AsyncSession, account_id: uuid.UUID, payload: NowPlayingIn
) -> dict[str, Any]:
    now = now_iso()
    lease = now + datetime.timedelta(minutes=payload.lease_minutes)
    row = await db.scalar(
        select(ActivitySession)
        .where(
            ActivitySession.account_id == account_id,
            ActivitySession.manual_id == payload.manual_id,
            ActivitySession.ended_at.is_(None),
        )
        .order_by(ActivitySession.created_at.desc())
        .limit(1)
    )
    if row is None:
        row = ActivitySession(
            account_id=account_id,
            manual_id=payload.manual_id,
            started_at=now,
        )
        db.add(row)
    row.domain = payload.domain
    row.title = payload.title or "Unknown"
    row.subtitle = payload.subtitle
    row.caption = payload.caption
    row.artwork_url = payload.artwork_url
    row.large_image = payload.large_image
    row.small_image = payload.small_image
    row.provider = payload.provider
    row.provider_key = payload.provider_key
    row.meta = payload.meta
    row.lease_minutes = payload.lease_minutes
    row.lease_expires_at = lease
    await db.flush()
    await _push_presence(db, account_id)
    return session_json(row)


async def end_now_playing(
    db: AsyncSession, account_id: uuid.UUID, manual_id: str
) -> None:
    await db.execute(
        update(ActivitySession)
        .where(
            ActivitySession.account_id == account_id,
            ActivitySession.manual_id == manual_id,
            ActivitySession.ended_at.is_(None),
        )
        .values(ended_at=now_iso(), updated_at=now_iso())
    )
    await _push_presence(db, account_id)


# ── 播放记录 ────────────────────────────────────────────────────────────
async def add_scrobbles(
    db: AsyncSession, account_id: uuid.UUID, rows: list[ScrobbleIn]
) -> None:
    now = now_iso()
    for payload in rows:
        db.add(
            ActivityScrobble(
                account_id=account_id,
                catalog_id=payload.catalog_id,
                domain=payload.domain,
                client_name=payload.client_name,
                title=payload.title,
                subtitle=payload.subtitle,
                caption=payload.caption,
                artwork_url=payload.artwork_url,
                listened_seconds=payload.listened_seconds,
                duration_seconds=payload.duration_seconds,
                played_at=now,
                meta={"urn": payload.urn} if payload.urn else None,
            )
        )
    await db.flush()


async def list_scrobbles(
    db: AsyncSession,
    account_id: uuid.UUID,
    *,
    domain: str | None,
    offset: int,
    take: int,
) -> list[dict[str, Any]]:
    stmt = select(ActivityScrobble).where(
        ActivityScrobble.account_id == account_id
    )
    if domain:
        stmt = stmt.where(ActivityScrobble.domain == domain)
    rows = (
        await db.scalars(
            stmt.order_by(ActivityScrobble.played_at.desc())
            .offset(offset)
            .limit(take)
        )
    ).all()
    catalogs = await _catalogs_by_id(
        db, [row.catalog_id for row in rows if row.catalog_id]
    )
    return [
        scrobble_json(row, _catalog_of(catalogs, row.catalog_id))
        for row in rows
    ]


async def stats(
    db: AsyncSession, account_id: uuid.UUID, *, domain: str | None
) -> dict[str, Any]:
    base = ActivityScrobble.account_id == account_id
    if domain:
        base = base & (ActivityScrobble.domain == domain)
    total, seconds = (
        await db.execute(
            select(
                func.count(ActivityScrobble.id),
                func.coalesce(func.sum(ActivityScrobble.listened_seconds), 0),
            ).where(base)
        )
    ).one()
    breakdown = (
        await db.execute(
            select(ActivityScrobble.domain, func.count(ActivityScrobble.id))
            .where(base)
            .group_by(ActivityScrobble.domain)
        )
    ).all()
    top = (
        await db.execute(
            select(
                ActivityScrobble.title,
                func.count(ActivityScrobble.id),
                func.coalesce(func.sum(ActivityScrobble.listened_seconds), 0),
            )
            .where(base)
            .group_by(ActivityScrobble.title)
            .order_by(func.count(ActivityScrobble.id).desc())
            .limit(5)
        )
    ).all()
    creator = func.trim(ActivityScrobble.subtitle)
    creators = (await db.execute(select(
        creator, func.count(ActivityScrobble.id),
        func.coalesce(func.sum(ActivityScrobble.listened_seconds), 0),
    ).where(base, creator.is_not(None), creator != "").group_by(creator)
      .order_by(func.count(ActivityScrobble.id).desc(), creator).limit(5))).all()
    days = await db.scalar(
        select(
            func.count(
                func.distinct(func.date(ActivityScrobble.played_at))
            )
        ).where(base)
    )
    return {
        "account_id": str(account_id),
        "domain": domain,
        "total_scrobbles": int(total or 0),
        "total_seconds": int(seconds or 0),
        "top_items": [
            {"name": title or "", "count": int(count), "seconds": int(sec)}
            for title, count, sec in top
        ],
        "top_creators": [
            {"name": name, "count": int(count), "seconds": int(seconds)}
            for name, count, seconds in creators
        ],
        "domain_breakdown": {
            name: int(count) for name, count in breakdown if count
        },
        "days_active": int(days or 0),
    }


# ── 清单 / 收藏 ─────────────────────────────────────────────────────────
async def _catalogs_by_id(
    db: AsyncSession, ids: list[str]
) -> dict[str, ActivityCatalogItem]:
    uuids: list[uuid.UUID] = []
    for raw in ids:
        try:
            uuids.append(uuid.UUID(raw))
        except ValueError:
            continue
    if not uuids:
        return {}
    rows = (
        await db.scalars(
            select(ActivityCatalogItem).where(
                ActivityCatalogItem.id.in_(uuids)
            )
        )
    ).all()
    return {str(row.id): row for row in rows}


def _catalog_of(
    catalogs: dict[str, ActivityCatalogItem], catalog_id: str | None
) -> ActivityCatalogItem | None:
    return catalogs.get(catalog_id) if catalog_id else None


async def list_collections(
    db: AsyncSession,
    account_id: uuid.UUID,
    *,
    domain: str | None,
    kind: str | None,
    offset: int,
    take: int,
) -> list[dict[str, Any]]:
    stmt = select(ActivityCollection).where(
        ActivityCollection.account_id == account_id
    )
    if domain:
        stmt = stmt.where(ActivityCollection.domain == domain)
    if kind:
        stmt = stmt.where(ActivityCollection.kind == kind)
    rows = (
        await db.scalars(
            stmt.order_by(ActivityCollection.created_at.desc())
            .offset(offset)
            .limit(take)
        )
    ).all()
    return [collection_json(row) for row in rows]


async def get_collection(
    db: AsyncSession, account_id: uuid.UUID, collection_id: uuid.UUID
) -> dict[str, Any]:
    row = await _own_collection(db, account_id, collection_id)
    item_rows = (
        await db.scalars(
            select(ActivityCollectionItem)
            .where(ActivityCollectionItem.collection_id == row.id)
            .order_by(
                ActivityCollectionItem.position, ActivityCollectionItem.id
            )
        )
    ).all()
    catalogs = await _catalogs_by_id(
        db, [item.catalog_id for item in item_rows if item.catalog_id]
    )
    items = [
        item_json(
            item,
            domain=row.domain,
            catalog=_catalog_of(catalogs, item.catalog_id),
        )
        for item in item_rows
    ]
    return collection_json(row, items=items)


async def create_collection(
    db: AsyncSession, account_id: uuid.UUID, payload: CollectionIn
) -> dict[str, Any]:
    row = ActivityCollection(
        account_id=account_id,
        domain=payload.domain,
        kind=payload.kind,
        name=payload.name,
        description=payload.description,
        is_public=payload.is_public,
    )
    db.add(row)
    await db.flush()
    return collection_json(row)


async def update_collection(
    db: AsyncSession,
    account_id: uuid.UUID,
    collection_id: uuid.UUID,
    payload: CollectionPatch,
) -> dict[str, Any]:
    row = await _own_collection(db, account_id, collection_id)
    if payload.name is not None:
        row.name = payload.name
    if "description" in payload.model_fields_set:
        row.description = payload.description or None
    if "is_public" in payload.model_fields_set:
        row.is_public = bool(payload.is_public)
    if "artwork_url" in payload.model_fields_set:
        row.artwork_url = payload.artwork_url or None
    await db.flush()
    return collection_json(row)


async def delete_collection(
    db: AsyncSession, account_id: uuid.UUID, collection_id: uuid.UUID
) -> None:
    row = await _own_collection(db, account_id, collection_id)
    await db.delete(row)
    await db.flush()


async def add_collection_item(
    db: AsyncSession,
    account_id: uuid.UUID,
    collection_id: uuid.UUID,
    payload: CollectionItemIn,
) -> dict[str, Any]:
    collection = await _own_collection(db, account_id, collection_id)
    next_position = await db.scalar(
        select(func.coalesce(func.max(ActivityCollectionItem.position), -1))
        .where(ActivityCollectionItem.collection_id == collection.id)
    )
    row = ActivityCollectionItem(
        collection_id=collection.id,
        catalog_id=payload.catalog_id,
        title=payload.title,
        subtitle=payload.subtitle,
        artwork_url=payload.artwork_url,
        position=int(next_position or 0) + 1,
        status=payload.status,
        rating=payload.rating,
        note=payload.note,
        progress=payload.progress,
        volume_progress=payload.volume_progress,
        kind=payload.kind or "",
    )
    db.add(row)
    await db.flush()
    catalogs = await _catalogs_by_id(
        db, [row.catalog_id] if row.catalog_id else []
    )
    return item_json(
        row,
        domain=collection.domain,
        catalog=_catalog_of(catalogs, row.catalog_id),
    )


async def patch_collection_item(
    db: AsyncSession,
    account_id: uuid.UUID,
    collection_id: uuid.UUID,
    item_id: uuid.UUID,
    payload: CollectionItemPatch,
) -> dict[str, Any]:
    collection = await _own_collection(db, account_id, collection_id)
    row = await db.scalar(
        select(ActivityCollectionItem).where(
            ActivityCollectionItem.id == item_id,
            ActivityCollectionItem.collection_id == collection.id,
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "collection item not found")
    for field in payload.model_fields_set:
        setattr(row, field, getattr(payload, field))
    await db.flush()
    catalogs = await _catalogs_by_id(
        db, [row.catalog_id] if row.catalog_id else []
    )
    return item_json(
        row,
        domain=collection.domain,
        catalog=_catalog_of(catalogs, row.catalog_id),
    )


async def remove_collection_item(
    db: AsyncSession,
    account_id: uuid.UUID,
    collection_id: uuid.UUID,
    item_id: uuid.UUID,
) -> None:
    collection = await _own_collection(db, account_id, collection_id)
    row = await db.scalar(
        select(ActivityCollectionItem).where(
            ActivityCollectionItem.id == item_id,
            ActivityCollectionItem.collection_id == collection.id,
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "collection item not found")
    await db.delete(row)
    await db.flush()


async def _own_collection(
    db: AsyncSession, account_id: uuid.UUID, collection_id: uuid.UUID
) -> ActivityCollection:
    row = await db.scalar(
        select(ActivityCollection).where(
            ActivityCollection.id == collection_id,
            ActivityCollection.account_id == account_id,
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "collection not found")
    return row


async def _favourites_collection(
    db: AsyncSession, account_id: uuid.UUID, domain: str, *, create: bool
) -> ActivityCollection | None:
    row = await db.scalar(
        select(ActivityCollection).where(
            ActivityCollection.account_id == account_id,
            ActivityCollection.domain == domain,
            ActivityCollection.kind == "favorites",
        )
    )
    if row is None and create:
        row = ActivityCollection(
            account_id=account_id,
            domain=domain,
            kind="favorites",
            name="Favorites",
            is_public=True,
        )
        db.add(row)
        await db.flush()
    return row


async def list_favourites(
    db: AsyncSession, account_id: uuid.UUID, domain: str
) -> list[dict[str, Any]]:
    collection = await _favourites_collection(
        db, account_id, domain, create=False
    )
    if collection is None:
        return []
    rows = (
        await db.scalars(
            select(ActivityCollectionItem)
            .where(ActivityCollectionItem.collection_id == collection.id)
            .order_by(
                ActivityCollectionItem.position, ActivityCollectionItem.id
            )
        )
    ).all()
    catalogs = await _catalogs_by_id(
        db, [row.catalog_id for row in rows if row.catalog_id]
    )
    return [
        item_json(
            row,
            domain=domain,
            catalog=_catalog_of(catalogs, row.catalog_id),
        )
        for row in rows
    ]


async def set_favourite(
    db: AsyncSession,
    account_id: uuid.UUID,
    domain: str,
    payload: FavouriteIn,
) -> dict[str, Any]:
    collection = await _favourites_collection(
        db, account_id, domain, create=True
    )
    assert collection is not None
    row = None
    if payload.catalog_id:
        row = await db.scalar(
            select(ActivityCollectionItem).where(
                ActivityCollectionItem.collection_id == collection.id,
                ActivityCollectionItem.catalog_id == payload.catalog_id,
            )
        )
    elif payload.title:
        row = await db.scalar(
            select(ActivityCollectionItem).where(
                ActivityCollectionItem.collection_id == collection.id,
                ActivityCollectionItem.title == payload.title,
            )
        )
    if row is None:
        next_position = await db.scalar(
            select(
                func.coalesce(func.max(ActivityCollectionItem.position), -1)
            ).where(ActivityCollectionItem.collection_id == collection.id)
        )
        row = ActivityCollectionItem(
            collection_id=collection.id,
            position=int(next_position or 0) + 1,
        )
        db.add(row)
    row.catalog_id = payload.catalog_id
    row.title = payload.title
    row.subtitle = payload.subtitle
    row.artwork_url = payload.artwork_url
    row.kind = payload.kind
    await db.flush()
    catalogs = await _catalogs_by_id(
        db, [row.catalog_id] if row.catalog_id else []
    )
    return item_json(
        row,
        domain=domain,
        catalog=_catalog_of(catalogs, row.catalog_id),
    )


async def unset_favourite(
    db: AsyncSession, account_id: uuid.UUID, domain: str, catalog_id: str
) -> None:
    collection = await _favourites_collection(
        db, account_id, domain, create=False
    )
    if collection is None:
        return
    await db.execute(
        delete(ActivityCollectionItem).where(
            ActivityCollectionItem.collection_id == collection.id,
            ActivityCollectionItem.catalog_id == catalog_id,
        )
    )


# ── 目录 ────────────────────────────────────────────────────────────────
async def get_catalog_item(
    db: AsyncSession, catalog_id: str
) -> dict[str, Any]:
    """按本地 id / slug / provider_key / urn 解析目录条目。

    桌面的 ``catalog_id`` 来自播放记录或清单条目，可能是本地 uuid，也可能是
    外部目录标识；逐层匹配，全部落空才 404（桌面据此显示占位）。
    """
    row: ActivityCatalogItem | None = None
    with contextlib.suppress(ValueError):
        row = await db.get(ActivityCatalogItem, uuid.UUID(catalog_id))
    if row is None:
        row = await db.scalar(
            select(ActivityCatalogItem)
            .where(
                or_(
                    ActivityCatalogItem.slug == catalog_id,
                    ActivityCatalogItem.provider_key == catalog_id,
                    ActivityCatalogItem.urn == catalog_id,
                )
            )
            .order_by(ActivityCatalogItem.id)
            .limit(1)
        )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "catalog item not found")
    payload = catalog_json(row)
    assert payload is not None
    return payload


async def search_catalog(
    db: AsyncSession,
    query: str,
    *,
    domain: str | None,
    take: int,
) -> list[dict[str, Any]]:
    pattern = f"%{query.strip()}%"
    stmt = select(ActivityCatalogItem).where(
        or_(
            ActivityCatalogItem.title.ilike(pattern),
            ActivityCatalogItem.slug.ilike(pattern),
            ActivityCatalogItem.provider_key.ilike(pattern),
        )
    )
    if domain:
        stmt = stmt.where(ActivityCatalogItem.domain == domain)
    rows = (
        await db.scalars(stmt.order_by(ActivityCatalogItem.id).limit(take))
    ).all()
    return [
        payload
        for payload in (catalog_json(row) for row in rows)
        if payload is not None
    ]


# ── 评价 ────────────────────────────────────────────────────────────────
async def list_reviews(
    db: AsyncSession,
    account_id: uuid.UUID,
    *,
    catalog_id: str,
    friends_only: bool,
    offset: int,
    take: int,
) -> list[dict[str, Any]]:
    stmt = select(ActivityReview).where(
        ActivityReview.catalog_id == catalog_id
    )
    if friends_only:
        # 函数内导入：interaction 会反向用 activity，顶层相互导入会成环。
        from app.modules.interaction.friends_service import list_friends

        friend_ids = await list_friends(db, account_id)
        if not friend_ids:
            return []
        stmt = stmt.where(ActivityReview.account_id.in_(friend_ids))
    rows = (
        await db.scalars(
            stmt.order_by(
                ActivityReview.updated_at.desc(), ActivityReview.id
            )
            .offset(offset)
            .limit(take)
        )
    ).all()
    return [review_json(row) for row in rows]


async def review_stats(
    db: AsyncSession, catalog_id: str
) -> dict[str, Any]:
    """作品评价统计：评分聚合 + 公开清单里的追踪状态 + 播放次数。

    ``status_counts`` / ``tracker_count`` 只算 ``is_public`` 的清单，避免把
    私有清单的阅读状态泄漏成公开统计。
    """
    rated = ActivityReview.rating.is_not(None)
    avg, rated_count, review_count = (
        await db.execute(
            select(
                func.avg(ActivityReview.rating).filter(rated),
                func.count(ActivityReview.id).filter(rated),
                func.count(ActivityReview.id),
            ).where(ActivityReview.catalog_id == catalog_id)
        )
    ).one()
    distribution_rows = (
        await db.execute(
            select(ActivityReview.rating, func.count(ActivityReview.id))
            .where(ActivityReview.catalog_id == catalog_id, rated)
            .group_by(ActivityReview.rating)
        )
    ).all()
    public_items = (
        ActivityCollectionItem.catalog_id == catalog_id,
        ActivityCollection.is_public.is_(True),
    )
    status_rows = (
        await db.execute(
            select(
                ActivityCollectionItem.status,
                func.count(func.distinct(ActivityCollection.account_id)),
            )
            .join(
                ActivityCollection,
                ActivityCollection.id == ActivityCollectionItem.collection_id,
            )
            .where(
                *public_items,
                ActivityCollectionItem.status.is_not(None),
            )
            .group_by(ActivityCollectionItem.status)
        )
    ).all()
    tracker_count = await db.scalar(
        select(func.count(func.distinct(ActivityCollection.account_id)))
        .select_from(ActivityCollectionItem)
        .join(
            ActivityCollection,
            ActivityCollection.id == ActivityCollectionItem.collection_id,
        )
        .where(*public_items)
    )
    scrobble_count = await db.scalar(
        select(func.count(ActivityScrobble.id)).where(
            ActivityScrobble.catalog_id == catalog_id
        )
    )
    count = int(rated_count or 0)
    return {
        "catalog_id": catalog_id,
        "average": float(avg) if avg is not None else 0.0,
        "count": count,
        "review_count": int(review_count or 0),
        "distribution": {
            str(rating): int(total)
            for rating, total in distribution_rows
            if rating is not None and total
        },
        "status_counts": {
            status: int(total)
            for status, total in status_rows
            if status is not None and total
        },
        "tracker_count": int(tracker_count or 0),
        "scrobble_count": int(scrobble_count or 0),
    }


async def get_my_review(
    db: AsyncSession, account_id: uuid.UUID, catalog_id: str
) -> dict[str, Any]:
    row = await db.scalar(
        select(ActivityReview).where(
            ActivityReview.account_id == account_id,
            ActivityReview.catalog_id == catalog_id,
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "review not found")
    return review_json(row)


async def set_review(
    db: AsyncSession, account_id: uuid.UUID, payload: ReviewIn
) -> dict[str, Any]:
    row = await db.scalar(
        select(ActivityReview).where(
            ActivityReview.account_id == account_id,
            ActivityReview.catalog_id == payload.catalog_id,
        )
    )
    if row is None:
        row = ActivityReview(
            account_id=account_id, catalog_id=payload.catalog_id
        )
        db.add(row)
    if "rating" in payload.model_fields_set:
        row.rating = payload.rating
    if "body" in payload.model_fields_set:
        row.body = payload.body
    await db.flush()
    return review_json(row)


async def delete_review(
    db: AsyncSession, account_id: uuid.UUID, review_id: uuid.UUID
) -> None:
    row = await db.scalar(
        select(ActivityReview).where(
            ActivityReview.id == review_id,
            ActivityReview.account_id == account_id,
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "review not found")
    await db.delete(row)
    await db.flush()


# ── Bangumi 配置 ────────────────────────────────────────────────────────
async def get_bangumi(db: AsyncSession, account_id: uuid.UUID) -> dict[str, Any]:
    row = await db.get(ActivityBangumiConnection, account_id)
    return bangumi_json(row)


async def patch_bangumi(
    db: AsyncSession, account_id: uuid.UUID, payload: BangumiPatch
) -> dict[str, Any]:
    row = await db.get(ActivityBangumiConnection, account_id)
    if row is None:
        row = ActivityBangumiConnection(account_id=account_id)
        db.add(row)
    if "sync_enabled" in payload.model_fields_set:
        row.sync_enabled = bool(payload.sync_enabled)
    if "conflict_policy" in payload.model_fields_set:
        row.conflict_policy = payload.conflict_policy or "remote"
    await db.flush()
    return bangumi_json(row)


async def sync_bangumi(db: AsyncSession, account_id: uuid.UUID) -> dict[str, Any]:
    """没有真实 Bangumi 集成，同步只更新 ``last_synced_at`` 并返回全零计数。"""
    row = await db.get(ActivityBangumiConnection, account_id)
    if row is not None:
        row.last_synced_at = now_iso()
        await db.flush()
    return {
        "pulled": 0,
        "pushed": 0,
        "removed": 0,
        "conflicts": 0,
        "skipped": 0,
        "failed": 0,
    }
