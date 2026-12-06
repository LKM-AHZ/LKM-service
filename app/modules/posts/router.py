"""``/sphere`` 帖子兼容 REST 面（裸 JSON，分页总数放 ``X-Total``）。

desktop 的 Solar SDK 直接解析 SnPost/SnPostReaction 等模型，故**不走 ApiResp 信封**。
固定路径必须排在 ``/posts/{post_id}`` 之前注册，否则 ``/posts/drafts`` 会被当作帖子 id。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.posts import service
from app.modules.posts.models import SUB_KIND_CATEGORY, SUB_KIND_TAG
from app.modules.posts.schemas import (
    BatchDelete,
    BatchVisibility,
    CollectionCreate,
    CollectionPostsAdd,
    CollectionReorder,
    CollectionUpdate,
    PinCreate,
    PostCreate,
    PostUpdate,
    ReactionCreate,
    ReplyCreate,
)
from app.modules.publisher.service import get_publisher
from core.contracts import CurrentUser
from core.db.session import get_read_session, get_session
from core.ports.authz import get_current_user, get_optional_user

router = APIRouter(prefix="/sphere", tags=["posts"])


def _base_url(request: Request) -> str:
    return str(request.base_url)


def _uuid_or_404(value: str) -> uuid.UUID:
    parsed = service._parse_uuid(value)
    if parsed is None:
        from core.err import BizError, CommonErr

        raise BizError(CommonErr.NOT_FOUND, "帖子不存在")
    return parsed


# ── 固定路径（必须先于 /posts/{post_id}）────────────────────────────


@router.get("/posts")
async def list_posts(
    response: Response,
    request: Request,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    replies: bool | None = Query(default=None),
    orderDesc: bool = Query(default=True),
    shuffle: bool = Query(default=False),
    pub: str | None = Query(default=None),
    type: int | None = Query(default=None),
    tags: list[str] | None = Query(default=None),
    categories: list[str] | None = Query(default=None),
    pinned: bool | None = Query(default=None),
    order: str | None = Query(default=None),
    periodStart: int | None = Query(default=None),
    periodEnd: int | None = Query(default=None),
    query: str | None = Query(default=None),
    media: bool | None = Query(default=None),
    searchEngine: str | None = Query(default=None),
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    # searchEngine：当前只有单一检索实现，接受但不分流，避免客户端带参时 422。
    del searchEngine
    publisher_id = None
    if pub:
        publisher_id = (await get_publisher(db, pub)).id
    rows, total = await service.list_posts(
        db,
        offset=offset,
        take=take,
        publisher_id=publisher_id,
        replies=replies,
        pinned=pinned,
        type_=type,
        tags=tags,
        categories=categories,
        query=query,
        media=media,
        period_start=periodStart,
        period_end=periodEnd,
        order_desc=orderDesc,
        order=order,
        shuffle=shuffle,
    )
    response.headers["X-Total"] = str(total)
    return await service.serialize_posts(
        db, rows, cur.id if cur else None, _base_url(request)
    )


@router.get("/posts/drafts")
async def my_drafts(
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    rows = await service.my_drafts(db, cur.id)
    return await service.serialize_posts(db, rows, cur.id, _base_url(request))


@router.get("/posts/featured")
async def featured_posts(
    request: Request,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    rows = await service.list_featured(db)
    return await service.serialize_posts(
        db, rows, cur.id if cur else None, _base_url(request)
    )


@router.get("/posts/bookmarks")
async def bookmarked_posts(
    response: Response,
    request: Request,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    order: str | None = Query(default=None),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    del order
    rows, total = await service.list_bookmarks(
        db, account_id=cur.id, offset=offset, take=take
    )
    response.headers["X-Total"] = str(total)
    return await service.serialize_posts(db, rows, cur.id, _base_url(request))


@router.get("/posts/watch")
async def get_watch(
    cur: CurrentUser = Depends(get_current_user),
) -> list[dict[str, Any]]:
    del cur
    return service.default_watch_preferences()


@router.put("/posts/watch")
async def put_watch(
    payload: dict[str, Any] = Body(...),
    cur: CurrentUser = Depends(get_current_user),
) -> list[dict[str, Any]]:
    """通知偏好暂无后端事件来源：接受写入并返回当前默认值。"""
    del payload, cur
    return service.default_watch_preferences()


@router.post("/posts/batch/delete")
async def batch_delete(
    payload: BatchDelete,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.batch_delete(db, account_id=cur.id, post_ids=payload.post_ids)


@router.post("/posts/batch/visibility")
async def batch_visibility(
    payload: BatchVisibility,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.batch_visibility(db, account_id=cur.id, payload=payload)


@router.get("/posts/categories")
async def list_categories(
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    order: str = Query(default="usage"),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    items, total = await service.list_categories(
        db, order=order, offset=offset, take=take
    )
    response.headers["X-Total"] = str(total)
    return items


@router.get("/posts/categories/{slug}")
async def get_category(
    slug: str, db: AsyncSession = Depends(get_read_session)
) -> dict[str, Any]:
    return await service.get_category(db, slug)


@router.get("/posts/tags")
async def list_tags(
    response: Response,
    query: str | None = Query(default=None, max_length=100),
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    order: str = Query(default="usage"),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    items, total = await service.list_tags(
        db, order=order, offset=offset, take=take, query=query
    )
    response.headers["X-Total"] = str(total)
    return items


@router.get("/categories/subscriptions")
async def category_subscriptions(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    return await service.category_subscriptions(db, account_id=cur.id)


@router.post("/posts/categories/{slug}/subscribe")
async def subscribe_category(
    slug: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.set_subscription(
        db, account_id=cur.id, kind=SUB_KIND_CATEGORY, target=slug, on=True
    )


@router.post("/posts/categories/{slug}/unsubscribe")
async def unsubscribe_category(
    slug: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.set_subscription(
        db, account_id=cur.id, kind=SUB_KIND_CATEGORY, target=slug, on=False
    )


@router.get("/posts/categories/{slug}/subscription")
async def category_subscription(
    slug: str,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any] | None:
    if cur is None:
        return None
    return await service.get_subscription(
        db, account_id=cur.id, kind=SUB_KIND_CATEGORY, target=slug
    )


@router.post("/posts/tags/{slug}/subscribe")
async def subscribe_tag(
    slug: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.set_subscription(
        db, account_id=cur.id, kind=SUB_KIND_TAG, target=slug, on=True
    )


@router.post("/posts/tags/{slug}/unsubscribe")
async def unsubscribe_tag(
    slug: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.set_subscription(
        db, account_id=cur.id, kind=SUB_KIND_TAG, target=slug, on=False
    )


@router.get("/posts/tags/{slug}/subscription")
async def tag_subscription(
    slug: str,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any] | None:
    if cur is None:
        return None
    return await service.get_subscription(
        db, account_id=cur.id, kind=SUB_KIND_TAG, target=slug
    )


@router.post("/posts")
async def create_post(
    request: Request,
    payload: PostCreate,
    pub: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    row = await service.create_post(
        db, account_id=cur.id, publisher_name=pub, payload=payload
    )
    return (
        await service.serialize_posts(db, [row], cur.id, _base_url(request))
    )[0]


# ── 发布者帖子与合集 ─────────────────────────────────────────────────


@router.get("/publishers/{publisher_name}/posts")
async def publisher_posts(
    response: Response,
    request: Request,
    publisher_name: str,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    publisher = await get_publisher(db, publisher_name)
    rows, total = await service.publisher_posts(
        db, publisher=publisher, offset=offset, take=take
    )
    response.headers["X-Total"] = str(total)
    return await service.serialize_posts(
        db, rows, cur.id if cur else None, _base_url(request)
    )


@router.get("/publishers/{publisher_name}/collections")
async def list_collections(
    publisher_name: str, db: AsyncSession = Depends(get_read_session)
) -> list[dict[str, Any]]:
    publisher = await get_publisher(db, publisher_name)
    return await service.list_collections(db, publisher)


@router.post("/publishers/{publisher_name}/collections")
async def create_collection(
    publisher_name: str,
    payload: CollectionCreate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.create_collection(
        db,
        account_id=cur.id,
        publisher_name=publisher_name,
        payload=payload,
    )


@router.get("/publishers/{publisher_name}/collections/{slug}")
async def get_collection(
    publisher_name: str,
    slug: str,
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    publisher = await get_publisher(db, publisher_name)
    rows = await service.list_collections(db, publisher)
    for item in rows:
        if item["slug"] == slug:
            return item
    from core.err import BizError, CommonErr

    raise BizError(CommonErr.NOT_FOUND, "合集不存在")


@router.patch("/publishers/{publisher_name}/collections/{slug}")
async def update_collection(
    publisher_name: str,
    slug: str,
    payload: CollectionUpdate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.update_collection(
        db,
        account_id=cur.id,
        publisher_name=publisher_name,
        slug=slug,
        payload=payload,
    )


@router.delete("/publishers/{publisher_name}/collections/{slug}")
async def delete_collection(
    publisher_name: str,
    slug: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.delete_collection(
        db, account_id=cur.id, publisher_name=publisher_name, slug=slug
    )


@router.get("/publishers/{publisher_name}/collections/{slug}/posts")
async def collection_posts(
    response: Response,
    request: Request,
    publisher_name: str,
    slug: str,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    publisher = await get_publisher(db, publisher_name)
    rows, total = await service.collection_posts(
        db, publisher=publisher, slug=slug, offset=offset, take=take
    )
    response.headers["X-Total"] = str(total)
    return await service.serialize_posts(
        db, rows, cur.id if cur else None, _base_url(request)
    )


@router.post("/publishers/{publisher_name}/collections/{slug}/posts")
async def add_collection_post(
    publisher_name: str,
    slug: str,
    payload: dict[str, Any] = Body(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    post_ids = payload.get("post_ids")
    if not isinstance(post_ids, list):
        post_ids = [payload["post_id"]] if payload.get("post_id") else []
    await service.add_collection_posts(
        db,
        account_id=cur.id,
        publisher_name=publisher_name,
        slug=slug,
        post_ids=[str(value) for value in post_ids],
        remove=False,
    )


@router.delete(
    "/publishers/{publisher_name}/collections/{slug}/posts/{post_id}"
)
async def remove_collection_post(
    publisher_name: str,
    slug: str,
    post_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.add_collection_posts(
        db,
        account_id=cur.id,
        publisher_name=publisher_name,
        slug=slug,
        post_ids=[post_id],
        remove=True,
    )


@router.post("/publishers/{publisher_name}/collections/{slug}/posts/batch")
async def batch_add_collection_posts(
    publisher_name: str,
    slug: str,
    payload: CollectionPostsAdd,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.add_collection_posts(
        db,
        account_id=cur.id,
        publisher_name=publisher_name,
        slug=slug,
        post_ids=payload.post_ids,
        remove=False,
    )


@router.post(
    "/publishers/{publisher_name}/collections/{slug}/posts/batch/remove"
)
async def batch_remove_collection_posts(
    publisher_name: str,
    slug: str,
    payload: CollectionPostsAdd,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.add_collection_posts(
        db,
        account_id=cur.id,
        publisher_name=publisher_name,
        slug=slug,
        post_ids=payload.post_ids,
        remove=True,
    )


@router.put("/publishers/{publisher_name}/collections/{slug}/posts/reorder")
async def reorder_collection(
    publisher_name: str,
    slug: str,
    payload: CollectionReorder,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.reorder_collection(
        db,
        account_id=cur.id,
        publisher_name=publisher_name,
        slug=slug,
        post_ids=payload.post_ids,
    )


@router.get(
    "/publishers/{publisher_name}/collections/{slug}/posts/{post_id}/{direction}"
)
async def collection_neighbor(
    request: Request,
    publisher_name: str,
    slug: str,
    post_id: str,
    direction: str,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    from core.err import BizError, CommonErr

    if direction not in ("prev", "next"):
        raise BizError(CommonErr.NOT_FOUND, "没有相邻帖子")
    publisher = await get_publisher(db, publisher_name)
    row = await service.collection_neighbor(
        db,
        publisher=publisher,
        slug=slug,
        post_id=_uuid_or_404(post_id),
        direction=direction,
    )
    return (
        await service.serialize_posts(
            db, [row], cur.id if cur else None, _base_url(request)
        )
    )[0]


@router.get(
    "/publishers/{publisher_name}/collections/{slug}/subscription"
)
async def collection_subscription(
    publisher_name: str,
    slug: str,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any] | None:
    if cur is None:
        return None
    return await service.get_subscription(
        db,
        account_id=cur.id,
        kind="collection",
        target=f"{publisher_name}:{slug}",
    )


@router.post("/publishers/{publisher_name}/collections/{slug}/subscribe")
async def subscribe_collection(
    publisher_name: str,
    slug: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.set_subscription(
        db,
        account_id=cur.id,
        kind="collection",
        target=f"{publisher_name}:{slug}",
        on=True,
    )


@router.post("/publishers/{publisher_name}/collections/{slug}/unsubscribe")
async def unsubscribe_collection(
    publisher_name: str,
    slug: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.set_subscription(
        db,
        account_id=cur.id,
        kind="collection",
        target=f"{publisher_name}:{slug}",
        on=False,
    )


# ── 杂项兼容端点 ─────────────────────────────────────────────────────


@router.get("/account/publishing")
async def account_publishing(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    """桌面快速回复回填默认发布者（`/sphere/account/publishing`）。"""
    return await service.publishing_settings(db, cur.id)


@router.post("/autocomplete")
async def autocomplete(
    request: Request,
    payload: dict[str, Any] = Body(...),
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    """``@`` 前缀的作者联想；``:`` 短码等无数据源时返回空列表。"""
    del cur
    return await service.autocomplete(
        db, str(payload.get("content") or ""), _base_url(request)
    )


@router.post("/translate")
async def translate(
    text: str = Body(...),
    to: str | None = Query(default=None),
) -> str:
    """未配置翻译端点或调用失败时原样返回，避免帖子详情翻译按钮直接报错。"""
    return await service.translate(text, to)


# ── 探索画像 / 发现反馈 ─────────────────────────────────────────────


@router.get("/timeline/discovery/profile")
async def discovery_profile(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return await service.discovery_profile(db, cur.id)


@router.post("/timeline/discovery/reset")
async def discovery_reset(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.discovery_reset(db, cur.id)
    return {}


@router.post("/timeline/discovery/feedback")
async def discovery_feedback(
    payload: dict[str, Any] = Body(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.discovery_feedback(
        db,
        cur.id,
        kind=str(payload.get("kind") or ""),
        reference_id=str(payload.get("reference_id") or ""),
        feedback=str(payload.get("feedback") or ""),
        reason=payload.get("reason"),
        suppress=payload.get("suppress"),
    )
    return {}


@router.put("/timeline/discovery/weights")
async def discovery_weights(
    payload: dict[str, Any] = Body(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.discovery_weight(
        db,
        cur.id,
        kind=str(payload.get("kind") or ""),
        reference_id=str(payload.get("reference_id") or ""),
        score_delta=float(payload.get("score_delta") or 0.0),
        interaction_count=int(payload.get("interaction_count") or 1),
        signal_type=payload.get("signal_type"),
    )
    return {}


@router.post("/timeline/discovery/uninterested")
async def discovery_mark_uninterested(
    payload: dict[str, Any] = Body(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.discovery_uninterested(
        db,
        cur.id,
        kind=str(payload.get("kind") or ""),
        reference_id=str(payload.get("reference_id") or ""),
        uninterested=True,
    )
    return {}


@router.delete("/timeline/discovery/uninterested")
async def discovery_clear_uninterested(
    payload: dict[str, Any] = Body(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.discovery_uninterested(
        db,
        cur.id,
        kind=str(payload.get("kind") or ""),
        reference_id=str(payload.get("reference_id") or ""),
        uninterested=False,
    )
    return {}


# ── 单帖（动态路径，必须最后）───────────────────────────────────────


@router.get("/posts/{post_id}")
async def get_post(
    request: Request,
    post_id: str,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    row = await service.get_post(db, _uuid_or_404(post_id))
    row.views_total += 1
    await db.commit()
    return (
        await service.serialize_posts(
            db, [row], cur.id if cur else None, _base_url(request)
        )
    )[0]


@router.patch("/posts/{post_id}")
async def update_post(
    request: Request,
    post_id: str,
    payload: PostUpdate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    row = await service.get_post(db, _uuid_or_404(post_id))
    row = await service.update_post(
        db, account_id=cur.id, post=row, payload=payload
    )
    return (
        await service.serialize_posts(db, [row], cur.id, _base_url(request))
    )[0]


@router.delete("/posts/{post_id}")
async def delete_post(
    post_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    row = await service.get_post(db, _uuid_or_404(post_id))
    await service.delete_post(db, account_id=cur.id, post=row)


@router.post("/posts/{post_id}/publish")
async def publish_post(
    request: Request,
    post_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    row = await service.get_post(db, _uuid_or_404(post_id))
    row = await service.publish_post(db, account_id=cur.id, post=row)
    return (
        await service.serialize_posts(db, [row], cur.id, _base_url(request))
    )[0]


@router.post("/posts/{post_id}/pin")
async def pin_post(
    post_id: str,
    payload: PinCreate | None = Body(default=None),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    row = await service.get_post(db, _uuid_or_404(post_id))
    await service.set_pin(
        db,
        account_id=cur.id,
        post=row,
        mode=payload.mode if payload is not None else 0,
    )


@router.delete("/posts/{post_id}/pin")
async def unpin_post(
    post_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    row = await service.get_post(db, _uuid_or_404(post_id))
    await service.set_pin(db, account_id=cur.id, post=row, mode=None)


@router.post("/posts/{post_id}/boost")
async def boost_post(
    post_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    row = await service.get_post(db, _uuid_or_404(post_id))
    await service.set_boost(db, account_id=cur.id, post=row, on=True)


@router.delete("/posts/{post_id}/boost")
async def unboost_post(
    post_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    row = await service.get_post(db, _uuid_or_404(post_id))
    await service.set_boost(db, account_id=cur.id, post=row, on=False)


@router.get("/posts/{post_id}/forwards")
async def post_forwards(
    response: Response,
    request: Request,
    post_id: str,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    row = await service.get_post(db, _uuid_or_404(post_id))
    rows, total = await service.list_forwards(
        db, post=row, offset=offset, take=take
    )
    response.headers["X-Total"] = str(total)
    return await service.serialize_posts(
        db, rows, cur.id if cur else None, _base_url(request)
    )


@router.get("/posts/{post_id}/boosts")
async def post_boosts(
    response: Response,
    request: Request,
    post_id: str,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    row = await service.get_post(db, _uuid_or_404(post_id))
    items, total = await service.list_boosts(
        db, post=row, offset=offset, take=take, base_url=_base_url(request)
    )
    response.headers["X-Total"] = str(total)
    return items


@router.get("/posts/{post_id}/replies")
async def post_replies(
    response: Response,
    request: Request,
    post_id: str,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    order: str | None = Query(default=None),
    orderDesc: bool = Query(default=True),
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    del orderDesc
    parent = await service.get_post(db, _uuid_or_404(post_id))
    rows, total = await service.list_replies(
        db, parent_id=parent.id, offset=offset, take=take, order=order
    )
    response.headers["X-Total"] = str(total)
    return await service.serialize_posts(
        db, rows, cur.id if cur else None, _base_url(request)
    )


@router.get("/posts/{post_id}/replies/threaded")
async def threaded_replies(
    response: Response,
    request: Request,
    post_id: str,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    parent = await service.get_post(db, _uuid_or_404(post_id))
    nodes, total = await service.threaded_replies(
        db,
        parent_id=parent.id,
        offset=offset,
        take=take,
        base_url=_base_url(request),
        viewer_id=cur.id if cur else None,
    )
    response.headers["X-Total"] = str(total)
    return nodes


@router.get("/posts/{post_id}/replies/featured")
async def featured_replies(
    request: Request,
    post_id: str,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    parent = await service.get_post(db, _uuid_or_404(post_id))
    rows, _ = await service.list_replies(
        db, parent_id=parent.id, offset=0, take=3, order="popularity"
    )
    return await service.serialize_posts(
        db, rows, cur.id if cur else None, _base_url(request)
    )


@router.post("/posts/{post_id}/replies")
async def create_reply(
    request: Request,
    post_id: str,
    payload: ReplyCreate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    parent = await service.get_post(db, _uuid_or_404(post_id))
    row = await service.reply_to_post(
        db, account_id=cur.id, parent=parent, payload=payload
    )
    return (
        await service.serialize_posts(db, [row], cur.id, _base_url(request))
    )[0]


@router.get("/posts/{post_id}/reactions")
async def post_reactions(
    response: Response,
    request: Request,
    post_id: str,
    symbol: str | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    order: str | None = Query(default=None),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    del order
    post = await service.get_post(db, _uuid_or_404(post_id))
    items, total = await service.list_reactions(
        db,
        post=post,
        symbol=symbol,
        offset=offset,
        take=take,
        base_url=_base_url(request),
    )
    response.headers["X-Total"] = str(total)
    return items


@router.post("/posts/{post_id}/reactions")
async def add_reaction(
    post_id: str,
    payload: ReactionCreate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    post = await service.get_post(db, _uuid_or_404(post_id))
    await service.add_reaction(
        db, account_id=cur.id, post=post, symbol=payload.type
    )


@router.delete("/posts/{post_id}/reactions")
async def remove_reaction(
    post_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    post = await service.get_post(db, _uuid_or_404(post_id))
    await service.remove_reactions(db, account_id=cur.id, post=post)


@router.get("/posts/{post_id}/bookmark")
async def get_bookmark(
    post_id: str,
    response: Response,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any] | None:
    post = await service.get_post(db, _uuid_or_404(post_id))
    row = await service.get_bookmark(db, account_id=cur.id, post=post)
    if row is None:
        response.status_code = 204
        return None
    return {
        "id": str(row.id),
        "post_id": str(row.post_id),
        "account_id": str(row.account_id),
        "created_at": row.created_at,
        "updated_at": None,
    }


@router.post("/posts/{post_id}/bookmark")
async def set_bookmark(
    post_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    post = await service.get_post(db, _uuid_or_404(post_id))
    row = await service.set_bookmark(db, account_id=cur.id, post=post)
    return {
        "id": str(row.id),
        "post_id": str(row.post_id),
        "account_id": str(row.account_id),
        "created_at": row.created_at,
        "updated_at": None,
    }


@router.delete("/posts/{post_id}/bookmark")
async def unset_bookmark(
    post_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    post = await service.get_post(db, _uuid_or_404(post_id))
    await service.unset_bookmark(db, account_id=cur.id, post=post)


@router.get("/posts/{post_id}/chain")
async def post_chain(
    request: Request,
    post_id: str,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    post = await service.get_post(db, _uuid_or_404(post_id))
    return await service.post_chain(
        db, post, _base_url(request), cur.id if cur else None
    )


@router.get("/posts/{post_id}/thread")
async def post_thread(
    request: Request,
    post_id: str,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    post = await service.get_post(db, _uuid_or_404(post_id))
    return await service.thread_view(
        db, post=post, base_url=_base_url(request), viewer_id=cur.id if cur else None
    )
