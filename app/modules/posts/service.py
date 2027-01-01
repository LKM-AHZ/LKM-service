"""帖子域业务实现：帖子 CRUD/列表、回复线程、反应/收藏/转发/置顶、精选、
分类/标签订阅与发布者合集。

出参刻意保持旧平台 ``SnPost`` 的裸 JSON 形状（字段名 snake_case，嵌套 publisher /
account 批量读取 AUTH 身份及业务侧成长/信用/联系人），desktop 直接以 SDK 模型解析。
"""

from __future__ import annotations

import datetime
import logging
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.contracts import UserSnapshot
from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.modules.organizations.models import (
    ROLE_MEMBER,
    ROLE_OWNER,
    Organization,
    OrganizationMember,
    OrganizationSubscription,
    PostTag,
)
from app.modules.organizations.service import (
    get_membership,
    get_organization,
    require_role,
)
from app.modules.posts.models import (
    POST_TYPE_POST,
    SUB_KIND_CATEGORY,
    SUB_KIND_COLLECTION,
    SUB_KIND_TAG,
    VISIBILITY_PUBLIC,
    DiscoverySignal,
    Post,
    PostBookmark,
    PostBoost,
    PostCategory,
    PostCollection,
    PostCollectionItem,
    PostFeatured,
    PostReaction,
    PostSubscription,
    PostWatchPreference,
)
from app.modules.posts.schemas import (
    BatchVisibility,
    ReplyCreate,
    WatchUpdate,
)
from app.ports import files as files_port
from app.ports import notification as notification_port
from app.ports import points as points_port
from app.ports.accounts import account_data
from app.ports.snapshot import get_user_snapshot_batch, get_user_snapshot_by_username
from app.secrets import reveal

logger = logging.getLogger(__name__)

#: 翻译是帖子详情页的锦上添花，超时压短，失败即回退原文。
_TRANSLATE_TIMEOUT_S = 5.0

#: 反应符号 → attitude（0 反对/点赞，2 点踩；其余 1）。
REACTION_ATTITUDE = {
    "thumb_up": 0,
    "thumb_down": 2,
}


def _translate_client() -> httpx.AsyncClient:
    """翻译用的 HTTP 客户端工厂（测试注入 MockTransport 的挂点）。"""
    return httpx.AsyncClient(timeout=_TRANSLATE_TIMEOUT_S)


async def translate(text: str, to: str | None) -> str:
    """翻译 ``text``；未配置端点或调用失败时原样返回，绝不向客户端报错。

    端点按 LibreTranslate 兼容协议：``POST {q, source:"auto", target, format:"text"}``，
    返回 ``{"translatedText": ...}``。可选 API key 走 ``Authorization: Bearer``。
    """
    endpoint = (settings.translate_endpoint or "").strip()
    if not endpoint:
        return text
    api_key = reveal(settings.translate_api_key)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        async with _translate_client() as client:
            resp = await client.post(
                endpoint,
                json={
                    "q": text,
                    "source": "auto",
                    "target": to or "en",
                    "format": "text",
                },
                headers=headers,
            )
            resp.raise_for_status()
            translated = resp.json().get("translatedText")
        if isinstance(translated, str) and translated:
            return translated
    except Exception:  # 外部服务任何异常都回退原文，不阻塞帖子详情
        logger.warning("翻译调用失败，回退原文：endpoint=%s", endpoint, exc_info=True)
    return text


def _parse_uuid(value: str | uuid.UUID | None) -> uuid.UUID | None:
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


# ── 出参构造 ──────────────────────────────────────────────────────────


def _file_ref(
    file_id: str | uuid.UUID,
    *,
    refs: dict[str, dict[str, Any]] | None = None,
    image: bool = False,
) -> dict[str, Any]:
    """旧平台 ``SnCloudFileReference`` 引用。

    附件有真实元数据时按 id 取（MIME 决定桌面渲染成图片/视频/文件卡片）；
    发布者图标、合集封面这类「按约定就是图片」的字段没有查询时仍带上
    ``image/*``，让桌面走 LKM 预览而不是退回旧 ``/drive``。
    """
    key = str(file_id)
    if refs:
        found = refs.get(key)
        if found is None:
            try:
                found = refs.get(str(uuid.UUID(key)))
            except (TypeError, ValueError):
                found = None
        if found is not None:
            return found
    ref: dict[str, Any] = {"id": key, "name": ""}
    if image:
        ref["mime_type"] = "image/*"
    return ref


def _account_dict(
    snapshot: UserSnapshot | None,
    user_id: uuid.UUID,
    *,
    timestamp: datetime.datetime,
    base_url: str,
) -> dict[str, Any]:
    name = snapshot.username if snapshot is not None else str(user_id)
    nick = name
    picture = None
    if snapshot is not None:
        nick = snapshot.nickname or snapshot.display_name or name
        if snapshot.avatar:
            picture = {
                "id": snapshot.avatar,
                "name": "avatar",
                "mime_type": "image/*",
                "url": f"{base_url}api/v1/auth/avatar/{user_id}?v={snapshot.avatar}",
            }
    return {
        "id": str(user_id),
        "name": name,
        "nick": nick,
        "language": "zh_CN",
        "region": "",
        "is_superuser": snapshot is not None and snapshot.role == "admin",
        "profile": {
            "id": str(user_id),
            "first_name": "",
            "middle_name": "",
            "last_name": "",
            "bio": snapshot.bio if snapshot is not None else "",
            "gender": "",
            "pronouns": "",
            "location": "",
            "time_zone": "",
            "birthday": None,
            "links": [],
            "last_seen_at": None,
            "active_badge": snapshot.active_badge if snapshot is not None else None,
            "picture": picture,
            "background": None,
            "verification": None,
            "username_color": None,
            "created_at": timestamp,
            "updated_at": timestamp,
            "deleted_at": None,
        },
        "perk_subscription": None,
        "badges": [],
        "contacts": [],
        "activated_at": snapshot.activated_at if snapshot is not None else None,
        "created_at": timestamp,
        "updated_at": timestamp,
        "deleted_at": None,
    }


def _publisher_dict(
    organization: Organization,
    owner_snapshot: UserSnapshot | None,
    base_url: str,
) -> dict[str, Any]:
    account = None
    if owner_snapshot is not None:
        account = _account_dict(
            owner_snapshot,
            owner_snapshot.user_id,
            timestamp=organization.created_at,
            base_url=base_url,
        )
    return {
        "id": str(organization.id),
        "type": 1,
        "name": organization.name,
        "nick": organization.nick,
        "bio": organization.bio,
        "picture": (
            _file_ref(organization.picture_id, image=True)
            if organization.picture_id is not None
            else None
        ),
        "background": (
            _file_ref(organization.background_id, image=True)
            if organization.background_id is not None
            else None
        ),
        "account_id": account["id"] if account is not None else None,
        "account": account,
        "created_at": organization.created_at,
        "updated_at": organization.updated_at,
        "deleted_at": organization.deleted_at,
    }


def _account_publisher_dict(
    snapshot: UserSnapshot | None,
    account_id: uuid.UUID,
    base_url: str,
) -> dict[str, Any]:
    """个人账号作为署名者时的 publisher 形状（与组织共用前端快照）。"""
    now = now_iso()
    name = snapshot.username if snapshot is not None else str(account_id)
    nick = (
        (snapshot.nickname or snapshot.display_name or name)
        if snapshot is not None
        else name
    )
    picture = None
    if snapshot is not None and snapshot.avatar:
        picture = {
            "id": snapshot.avatar,
            "name": "avatar",
            "mime_type": "image/*",
            "url": f"{base_url}api/v1/auth/avatar/{account_id}?v={snapshot.avatar}",
        }
    account = _account_dict(snapshot, account_id, timestamp=now, base_url=base_url)
    return {
        "id": str(account_id),
        "type": 0,
        "name": name,
        "nick": nick,
        "bio": snapshot.bio if snapshot is not None else "",
        "picture": picture,
        "background": None,
        "account_id": str(account_id),
        "account": account,
        "created_at": now,
        "updated_at": now,
        "deleted_at": None,
    }


def _tag_dict(slug: str) -> dict[str, Any]:
    return {
        "id": slug,
        "slug": slug,
        "name": slug,
        "owner_publisher_id": None,
        "owner_publisher": None,
        "is_protected": False,
        "is_event": False,
        "event_ends_at": None,
        "created_at": None,
        "updated_at": None,
        "posts": [],
        "usage": 0,
    }


def _category_dict(slug: str, name: str | None) -> dict[str, Any]:
    return {"id": slug, "slug": slug, "name": name or slug, "posts": [], "usage": 0}


def _collection_dict(
    row: PostCollection,
    publisher: dict[str, Any] | None = None,
) -> dict[str, Any]:
    owner_id = row.organization_id or row.account_id
    return {
        "id": str(row.id),
        "slug": row.slug,
        "name": row.name,
        "description": row.description,
        "publisher_id": str(owner_id) if owner_id is not None else "",
        "publisher": publisher,
        "background": (
            _file_ref(row.background_id, image=True)
            if row.background_id is not None
            else None
        ),
        "icon": (
            _file_ref(row.icon_id, image=True) if row.icon_id is not None else None
        ),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


async def _context(
    db: AsyncSession, rows: list[Post], base_url: str
) -> tuple[
    dict[uuid.UUID, dict[str, Any]],
    dict[uuid.UUID, dict[str, int]],
    dict[uuid.UUID, int],
    dict[uuid.UUID, list[dict[str, Any]]],
]:
    """批量取署名者（组织/个人账号）、反应计数、回复数与帖子所属合集。"""
    post_ids = [row.id for row in rows]
    collection_rows = (
        (
            await db.execute(
                select(PostCollectionItem.post_id, PostCollection)
                .join(
                    PostCollection,
                    PostCollection.id == PostCollectionItem.collection_id,
                )
                .where(
                    PostCollectionItem.post_id.in_(post_ids),
                    PostCollection.deleted_at.is_(None),
                )
            )
        ).all()
        if post_ids
        else []
    )
    org_ids = {
        row.organization_id for row in rows if row.organization_id is not None
    } | {
        collection.organization_id
        for _, collection in collection_rows
        if collection.organization_id is not None
    }
    signer_account_ids = {
        row.account_id for row in rows if row.organization_id is None
    } | {
        collection.account_id
        for _, collection in collection_rows
        if collection.organization_id is None and collection.account_id is not None
    }
    organizations = (
        {
            org.id: org
            for org in (
                await db.scalars(
                    select(Organization).where(Organization.id.in_(org_ids))
                )
            ).all()
        }
        if org_ids
        else {}
    )
    owners = (
        (
            await db.scalars(
                select(OrganizationMember).where(
                    OrganizationMember.organization_id.in_(org_ids),
                    OrganizationMember.role == ROLE_OWNER,
                    OrganizationMember.joined_at.is_not(None),
                )
            )
        ).all()
        if org_ids
        else []
    )
    owner_ids = {owner.account_id for owner in owners}
    snapshots = await get_user_snapshot_batch(
        db, user_ids=list(signer_account_ids | owner_ids)
    )
    owner_by_org = {owner.organization_id: owner.account_id for owner in owners}
    publisher_map: dict[uuid.UUID, dict[str, Any]] = {
        org_id: _publisher_dict(
            organization,
            snapshots.get(owner_by_org.get(org_id, uuid.UUID(int=0))),
            base_url,
        )
        for org_id, organization in organizations.items()
    }
    for account_id in signer_account_ids:
        publisher_map[account_id] = _account_publisher_dict(
            snapshots.get(account_id), account_id, base_url
        )

    reaction_rows = (
        (
            await db.execute(
                select(
                    PostReaction.post_id,
                    PostReaction.symbol,
                    func.count(),
                )
                .where(PostReaction.post_id.in_(post_ids))
                .group_by(PostReaction.post_id, PostReaction.symbol)
            )
        ).all()
        if post_ids
        else []
    )
    reactions: dict[uuid.UUID, dict[str, int]] = {}
    for post_id, symbol, count in reaction_rows:
        reactions.setdefault(post_id, {})[symbol] = int(count)

    reply_rows = (
        (
            await db.execute(
                select(Post.replied_post_id, func.count())
                .where(
                    Post.replied_post_id.in_(post_ids),
                    Post.deleted_at.is_(None),
                    Post.drafted_at.is_(None),
                )
                .group_by(Post.replied_post_id)
            )
        ).all()
        if post_ids
        else []
    )
    replies = {
        post_id: int(count) for post_id, count in reply_rows if post_id is not None
    }

    collections: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for post_id, collection in collection_rows:
        owner_id = collection.organization_id or collection.account_id
        collections.setdefault(post_id, []).append(
            _collection_dict(
                collection,
                publisher_map.get(owner_id) if owner_id is not None else None,
            )
        )
    return publisher_map, reactions, replies, collections


def _post_dict(
    row: Post,
    *,
    publishers: dict[uuid.UUID, dict[str, Any]],
    reactions: dict[uuid.UUID, dict[str, int]],
    replies: dict[uuid.UUID, int],
    collections: dict[uuid.UUID, list[dict[str, Any]]],
    made: dict[uuid.UUID, set[str]],
    bookmarked: set[uuid.UUID],
    author: dict[str, Any] | None,
    coauthors: list[dict[str, Any]] | None = None,
    nested: dict[uuid.UUID, dict[str, Any]] | None = None,
    file_refs: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    counts = reactions.get(row.id, {})
    upvotes = sum(
        count
        for symbol, count in counts.items()
        if REACTION_ATTITUDE.get(symbol, 1) == 0
    )
    downvotes = sum(
        count
        for symbol, count in counts.items()
        if REACTION_ATTITUDE.get(symbol, 1) == 2
    )
    nested = nested or {}
    signer_id = row.organization_id or row.account_id
    publisher = publishers.get(signer_id)
    return {
        "id": str(row.id),
        "title": row.title,
        "description": row.description,
        "language": row.language,
        "edited_at": row.edited_at,
        "drafted_at": row.drafted_at,
        "published_at": row.published_at,
        "visibility": row.visibility,
        "content": row.content,
        "slug": row.slug,
        "type": row.type,
        "meta": row.meta,
        "embed_view": row.embed_view,
        "views_unique": row.views_unique,
        "views_total": row.views_total,
        "upvotes": upvotes,
        "downvotes": downvotes,
        "replies_count": replies.get(row.id, 0),
        "threaded_replies_count": replies.get(row.id, 0),
        "pin_mode": row.pin_mode,
        "threaded_post_id": (
            str(row.threaded_post_id) if row.threaded_post_id else None
        ),
        "threaded_post": (
            nested.get(row.threaded_post_id)
            if row.threaded_post_id is not None
            else None
        ),
        "replied_post_id": (str(row.replied_post_id) if row.replied_post_id else None),
        "replied_post": (
            nested.get(row.replied_post_id) if row.replied_post_id is not None else None
        ),
        "forwarded_post_id": (
            str(row.forwarded_post_id) if row.forwarded_post_id else None
        ),
        "forwarded_post": (
            nested.get(row.forwarded_post_id)
            if row.forwarded_post_id is not None
            else None
        ),
        "chained_post_id": (str(row.chained_post_id) if row.chained_post_id else None),
        "chained_post": (
            nested.get(row.chained_post_id) if row.chained_post_id is not None else None
        ),
        "chained_posts": [],
        "chained_count": 0,
        "publisher_id": str(signer_id),
        "publisher": publisher,
        "account_id": str(row.account_id),
        "author": author,
        "coauthor_ids": list(row.coauthor_ids or []),
        "coauthors": coauthors or [],
        "is_cached": True,
        "content_type": row.type,
        "attachments": [
            _file_ref(fid, refs=file_refs) for fid in (row.attachments or [])
        ],
        "reactions_count": counts,
        "reactions_made": {symbol: True for symbol in made.get(row.id, set())},
        "reactions": [],
        "tags": [_tag_dict(slug) for slug in (row.tags or [])],
        "categories": [_category_dict(slug, None) for slug in (row.categories or [])],
        "board_id": (str(row.board_id) if row.board_id else None),
        "column_id": (str(row.column_id) if row.column_id else None),
        "collections": [],
        "publisher_collections": collections.get(row.id, []),
        "featured_records": [],
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "deleted_at": row.deleted_at,
        "is_bookmarked": row.id in bookmarked,
    }


@account_data
async def serialize_posts(
    db: AsyncSession,
    rows: list[Post],
    viewer_id: uuid.UUID | None,
    base_url: str,
    *,
    _include_chains: bool = True,
) -> list[dict[str, Any]]:
    """批量序列化；被引用的一层父帖（回复/转发/链）也一并带出。"""
    if not rows:
        return []
    publishers, reactions, replies, collections = await _context(db, rows, base_url)

    referenced_ids = {
        ref
        for row in rows
        for ref in (
            row.replied_post_id,
            row.forwarded_post_id,
            row.chained_post_id,
            row.threaded_post_id,
        )
        if ref is not None
    }
    parent_rows = (
        list((await db.scalars(select(Post).where(Post.id.in_(referenced_ids)))).all())
        if referenced_ids
        else []
    )
    parent_ctx = await _context(db, parent_rows, base_url) if parent_rows else None

    made: dict[uuid.UUID, set[str]] = {}
    bookmarked: set[uuid.UUID] = set()
    if viewer_id is not None:
        post_ids = [row.id for row in rows] + [row.id for row in parent_rows]
        for post_id, symbol in (
            await db.execute(
                select(PostReaction.post_id, PostReaction.symbol).where(
                    PostReaction.account_id == viewer_id,
                    PostReaction.post_id.in_(post_ids),
                )
            )
        ).all():
            made.setdefault(post_id, set()).add(symbol)
        bookmarked = set(
            (
                await db.scalars(
                    select(PostBookmark.post_id).where(
                        PostBookmark.account_id == viewer_id,
                        PostBookmark.post_id.in_(post_ids),
                    )
                )
            ).all()
        )

    all_rows = rows + parent_rows
    attachment_ids = {fid for row in all_rows for fid in (row.attachments or [])}
    file_refs = await files_port.file_refs(db, attachment_ids) if attachment_ids else {}

    def _coauthor_uuids(row: Post) -> list[uuid.UUID]:
        out: list[uuid.UUID] = []
        for raw in row.coauthor_ids or []:
            parsed = _parse_uuid(raw)
            if parsed is not None and parsed != row.account_id:
                out.append(parsed)
        return out

    coauthor_ids: set[uuid.UUID] = set()
    for row in rows + parent_rows:
        coauthor_ids.update(_coauthor_uuids(row))
    snapshots = await get_user_snapshot_batch(
        db,
        user_ids=list(
            {row.account_id for row in rows}
            | {row.account_id for row in parent_rows}
            | coauthor_ids
        ),
    )
    authors = {
        row.id: _account_dict(
            snapshots.get(row.account_id),
            row.account_id,
            timestamp=row.created_at,
            base_url=base_url,
        )
        for row in rows + parent_rows
    }

    def _coauthors(row: Post) -> list[dict[str, Any]]:
        return [
            _account_dict(
                snapshots.get(uid),
                uid,
                timestamp=row.created_at,
                base_url=base_url,
            )
            for uid in _coauthor_uuids(row)
        ]

    nested: dict[uuid.UUID, dict[str, Any]] = {}
    if parent_ctx is not None:
        p_publishers, p_reactions, p_replies, p_collections = parent_ctx
        for parent in parent_rows:
            nested[parent.id] = _post_dict(
                parent,
                publishers=p_publishers,
                reactions=p_reactions,
                replies=p_replies,
                collections=p_collections,
                made=made,
                bookmarked=bookmarked,
                author=authors.get(parent.id),
                coauthors=_coauthors(parent),
                file_refs=file_refs,
            )

    result = [
        _post_dict(
            row,
            publishers=publishers,
            reactions=reactions,
            replies=replies,
            collections=collections,
            made=made,
            bookmarked=bookmarked,
            author=authors.get(row.id),
            coauthors=_coauthors(row),
            nested=nested,
            file_refs=file_refs,
        )
        for row in rows
    ]
    from app.modules.posts.enrichment import enrich_posts

    await enrich_posts(
        db,
        rows + parent_rows,
        result + list(nested.values()),
        viewer_id,
        base_url,
        include_chains=_include_chains,
    )
    return result


# ── 查询 ──────────────────────────────────────────────────────────────


async def _posts_stmt(
    *,
    organization_id: uuid.UUID | None = None,
    account_id: uuid.UUID | None = None,
    replies: bool | None = None,
    pinned: bool | None = None,
    type_: int | None = None,
    tags: list[str] | None = None,
    categories: list[str] | None = None,
    query: str | None = None,
    media: bool | None = None,
    period_start: int | None = None,
    period_end: int | None = None,
    include_drafts: bool = False,
) -> Any:
    stmt = select(Post).where(Post.deleted_at.is_(None))
    if not include_drafts:
        stmt = stmt.where(Post.drafted_at.is_(None), Post.published_at.is_not(None))
    if organization_id is not None:
        stmt = stmt.where(Post.organization_id == organization_id)
    elif account_id is not None:
        stmt = stmt.where(Post.organization_id.is_(None), Post.account_id == account_id)
    if replies is False:
        stmt = stmt.where(Post.replied_post_id.is_(None))
    if pinned:
        stmt = stmt.where(Post.pinned_at.is_not(None))
    if type_ is not None:
        stmt = stmt.where(Post.type == type_)
    if tags:
        stmt = stmt.where(Post.tags.contains(tags))
    if categories:
        stmt = stmt.where(Post.categories.contains(categories))
    if query:
        like = f"%{query}%"
        stmt = stmt.where(
            or_(
                Post.title.ilike(like),
                Post.content.ilike(like),
                Post.description.ilike(like),
            )
        )
    if media:
        stmt = stmt.where(func.jsonb_array_length(Post.attachments) > 0)
    if period_start is not None:
        stmt = stmt.where(
            Post.created_at
            >= datetime.datetime.fromtimestamp(period_start, datetime.UTC)
        )
    if period_end is not None:
        stmt = stmt.where(
            Post.created_at <= datetime.datetime.fromtimestamp(period_end, datetime.UTC)
        )
    return stmt


#: 白名单排序列：未知字段一律回落 ``created_at desc``。
_ORDER_COLUMNS: dict[str, Any] = {
    "created_at": Post.created_at,
    "published_at": Post.published_at,
    "views_total": Post.views_total,
}


def _resolve_order(order: str | None, order_desc: bool) -> Any:
    """把客户端 ``order`` 串解析成白名单排序列。

    接受 ``field`` / ``field desc`` / ``field asc`` / ``field_desc`` / ``field_asc`` /
    ``-field`` / ``field:desc`` 等写法；未给方向时沿用 ``orderDesc``。未知字段回落
    ``created_at desc``，绝不报错。
    """
    token = (order or "").strip().lower()
    descending = order_desc
    if not token:
        return Post.created_at.desc() if descending else Post.created_at.asc()
    if token.startswith("-"):
        descending = True
        token = token[1:]
    token = token.replace(":", " ").replace("_desc", " desc").replace("_asc", " asc")
    parts = token.split()
    field_name = parts[0] if parts else ""
    column = _ORDER_COLUMNS.get(field_name)
    if column is None:
        return Post.created_at.desc()
    if len(parts) > 1:
        if parts[1] in {"desc", "descending"}:
            descending = True
        elif parts[1] in {"asc", "ascending"}:
            descending = False
    return column.desc() if descending else column.asc()


async def resolve_pub_filter(
    db: AsyncSession, pub: str
) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """解析 ``pub`` 过滤：先按组织 handle，再按账号用户名。"""
    organization = await db.scalar(
        select(Organization).where(
            Organization.name == pub, Organization.deleted_at.is_(None)
        )
    )
    if organization is not None:
        return organization.id, None
    snapshot = await get_user_snapshot_by_username(db, username=pub)
    if snapshot is not None:
        return None, snapshot.user_id
    raise BizError(CommonErr.NOT_FOUND, "组织或用户不存在")


async def list_posts(
    db: AsyncSession,
    *,
    offset: int,
    take: int,
    organization_id: uuid.UUID | None = None,
    account_id: uuid.UUID | None = None,
    replies: bool | None,
    pinned: bool | None,
    type_: int | None,
    tags: list[str] | None,
    categories: list[str] | None,
    query: str | None,
    media: bool | None,
    period_start: int | None,
    period_end: int | None,
    order_desc: bool = True,
    order: str | None = None,
    shuffle: bool = False,
    search_engine: str | None = None,
    viewer_id: uuid.UUID | None = None,
) -> tuple[list[Post], int]:
    stmt = await _posts_stmt(
        organization_id=organization_id,
        account_id=account_id,
        replies=replies,
        pinned=pinned,
        type_=type_,
        tags=tags,
        categories=categories,
        query=None,
        media=media,
        period_start=period_start,
        period_end=period_end,
    )
    stmt = stmt.where(
        Post.published_at <= now_iso(),
        or_(Post.visibility == 0, Post.account_id == viewer_id),
    )
    relevance = None
    if search_engine not in (None, "default", "fulltext", "semantic"):
        raise BizError(CommonErr.INVALID_INPUT, "未知搜索引擎")
    if query:
        from app.modules.posts.search import apply_search

        stmt, relevance = await apply_search(db, stmt, query, search_engine)
    total = int(
        (await db.scalar(select(func.count()).select_from(stmt.subquery()))) or 0
    )
    order_by = (
        func.random()
        if shuffle
        else (
            relevance
            if relevance is not None and not order
            else _resolve_order(order, order_desc)
        )
    )
    rows = (
        await db.scalars(
            stmt.order_by(order_by, Post.created_at.desc(), Post.id.desc())
            .offset(offset)
            .limit(take)
        )
    ).all()
    return list(rows), total


async def get_post(db: AsyncSession, post_id: uuid.UUID) -> Post:
    row = await db.scalar(
        select(Post).where(Post.id == post_id, Post.deleted_at.is_(None))
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "帖子不存在")
    return row


async def require_author(db: AsyncSession, post: Post, account_id: uuid.UUID) -> None:
    if post.account_id == account_id:
        return
    if str(account_id) in (post.coauthor_ids or []):
        return
    if post.organization_id is not None:
        membership = await get_membership(
            db, organization_id=post.organization_id, account_id=account_id
        )
        if membership is not None:
            return
    raise BizError(CommonErr.FORBIDDEN, "没有该帖子的权限")


async def require_organization(
    db: AsyncSession, organization_name: str, account_id: uuid.UUID
) -> Organization:
    organization = await get_organization(db, organization_name)
    await require_role(db, organization, account_id, ROLE_MEMBER)
    return organization


def _normalize_coauthor_ids(values: list[str], owner_id: uuid.UUID) -> list[str]:
    out: list[str] = []
    for raw in values:
        parsed = _parse_uuid(raw)
        if parsed is None or parsed == owner_id:
            continue
        text = str(parsed)
        if text not in out:
            out.append(text)
        if len(out) >= 20:
            break
    return out


# ── 写入 ──────────────────────────────────────────────────────────────


def _apply_payload(row: Post, payload: Any, *, creating: bool) -> None:
    for field in (
        "title",
        "description",
        "content",
        "language",
        "slug",
        "type",
        "visibility",
        "meta",
        "embed_view",
        "published_at",
        "drafted_at",
    ):
        value = getattr(payload, field, None)
        if value is not None or (not creating and field in payload.model_fields_set):
            setattr(row, field, value)
    if payload.attachments is not None:
        row.attachments = list(payload.attachments)
    if payload.tags is not None:
        row.tags = list(payload.tags)
    if payload.categories is not None:
        row.categories = list(payload.categories)
    coauthor_ids = getattr(payload, "coauthor_ids", None)
    if coauthor_ids is not None:
        row.coauthor_ids = _normalize_coauthor_ids(coauthor_ids, row.account_id)
    board_id = getattr(payload, "board_id", None)
    if board_id is not None:
        row.board_id = _parse_uuid(board_id)
    column_id = getattr(payload, "column_id", None)
    # 传了 column_mode 时由 _apply_column_participation 统一裁决专栏归属；
    # 未传 mode 的旧客户端走 column_id 直通（兼容既有 API 消费者）。
    if column_id is not None and getattr(payload, "column_mode", None) is None:
        row.column_id = _parse_uuid(column_id)
    if getattr(payload, "embeds", None):
        meta = dict(row.meta or {})
        meta["embeds"] = payload.embeds
        row.meta = meta
    thumbnail_id = getattr(payload, "thumbnail_id", None)
    if thumbnail_id is not None:
        row.attachments = list(dict.fromkeys([*row.attachments, thumbnail_id]))
    replied = getattr(payload, "replied_post_id", None)
    if replied is not None:
        row.replied_post_id = _parse_uuid(replied)
    forwarded = getattr(payload, "forwarded_post_id", None)
    if forwarded is not None:
        row.forwarded_post_id = _parse_uuid(forwarded)
    chained = getattr(payload, "chained_post_id", None)
    if chained is not None:
        row.chained_post_id = _parse_uuid(chained)


async def _apply_column_participation(
    db: AsyncSession, row: Post, payload: Any, *, account_id: uuid.UUID
) -> None:
    """专栏参与模式（columnMode）落库：join_existing 直挂 / apply 投稿 / none 清空。

    仅当请求显式携带 ``column_mode`` 时生效；否则专栏归属仍由旧的
    ``column_id`` 直通逻辑处理。调用时机：帖子行已 flush（create/update 均如此）。
    """
    from app.ports import columns as columns_port

    mode = getattr(payload, "column_mode", None)
    if mode is None:
        return
    if mode == "none":
        row.column_id = None
        return
    if mode not in ("join_existing", "apply"):
        raise BizError(CommonErr.INVALID_INPUT, "不支持的专栏参与模式")
    target = _parse_uuid(getattr(payload, "column_apply_id", None))
    if target is None:
        raise BizError(CommonErr.INVALID_INPUT, "缺少目标专栏")
    if not await columns_port.column_exists(db, target):
        raise BizError(CommonErr.NOT_FOUND, "专栏不存在")
    owner_id = await columns_port.column_owner_id(db, target)
    if mode == "join_existing":
        if owner_id != account_id:
            raise BizError(CommonErr.FORBIDDEN, "仅专栏主理人可直接加入，请改用投稿申请")
        row.column_id = target
        return
    # apply：投稿给专栏主理人审核，期间不挂专栏。
    # 向自己专栏投稿由 columns 域 create_post_application 统一拒绝
    # （POST_APPLICATION_SELF），此处不再重复校验。
    await columns_port.create_post_application(
        db,
        column_id=target,
        post_id=row.id,
        account_id=account_id,
        note=getattr(payload, "column_apply_note", None),
    )


async def create_post(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    organization_name: str | None,
    payload: Any,
) -> Post:
    organization = (
        await require_organization(db, organization_name, account_id)
        if organization_name
        else None
    )
    now = now_iso()
    row = Post(
        organization_id=organization.id if organization is not None else None,
        account_id=account_id,
        type=POST_TYPE_POST,
        visibility=0,
    )
    _apply_payload(row, payload, creating=True)
    if row.drafted_at is None and payload.published_at is None:
        row.published_at = now
    row.created_at = now
    row.updated_at = now
    db.add(row)
    await db.flush()
    owner = (
        CollectionOwner(organization_id=organization.id)
        if organization is not None
        else CollectionOwner(account_id=account_id)
    )
    await attach_collections(db, owner, row, payload.collection_ids)
    await _apply_column_participation(db, row, payload, account_id=account_id)
    await _notify_post_links(db, row, account_id)
    await db.commit()
    return row


async def update_post(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    post: Post,
    payload: Any,
) -> Post:
    await require_author(db, post, account_id)
    _apply_payload(post, payload, creating=False)
    post.edited_at = now_iso()
    owner = (
        CollectionOwner(organization_id=post.organization_id)
        if post.organization_id is not None
        else CollectionOwner(account_id=post.account_id)
    )
    await attach_collections(db, owner, post, getattr(payload, "collection_ids", None))
    await _apply_column_participation(db, post, payload, account_id=account_id)
    await notify_watchers(db, post, account_id, "edits")
    await db.commit()
    return post


async def delete_post(db: AsyncSession, *, account_id: uuid.UUID, post: Post) -> None:
    await require_author(db, post, account_id)
    post.deleted_at = now_iso()
    await db.commit()


async def publish_post(db: AsyncSession, *, account_id: uuid.UUID, post: Post) -> Post:
    await require_author(db, post, account_id)
    post.drafted_at = None
    post.published_at = now_iso()
    await _notify_post_links(db, post, account_id)
    await db.commit()
    return post


async def set_pin(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    post: Post,
    mode: int | None,
) -> Post:
    await require_author(db, post, account_id)
    post.pin_mode = mode
    post.pinned_at = now_iso() if mode is not None else None
    await db.commit()
    return post


# ── 回复 / 线程 ──────────────────────────────────────────────────────


def _thread_root(post: Post) -> uuid.UUID:
    return post.threaded_post_id or post.id


async def reply_to_post(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    parent: Post,
    payload: ReplyCreate,
) -> Post:
    now = now_iso()
    row = Post(
        organization_id=None,
        account_id=account_id,
        content=payload.content,
        title=payload.title,
        description=payload.description,
        attachments=list(payload.attachments),
        tags=list(payload.tags),
        categories=list(payload.categories),
        replied_post_id=parent.id,
        threaded_post_id=_thread_root(parent),
        published_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    await db.flush()
    await _notify_post_links(db, row, account_id)
    await db.commit()
    return row


async def list_replies(
    db: AsyncSession,
    *,
    parent_id: uuid.UUID,
    offset: int,
    take: int,
    order: str | None = None,
    order_desc: bool = True,
) -> tuple[list[Post], int]:
    stmt = select(Post).where(
        Post.replied_post_id == parent_id,
        Post.deleted_at.is_(None),
        Post.drafted_at.is_(None),
    )
    total = int(
        (await db.scalar(select(func.count()).select_from(stmt.subquery()))) or 0
    )
    if order == "popularity":
        popularity = (
            select(
                func.coalesce(
                    func.sum(case((PostReaction.attitude == 2, -1), else_=1)), 0
                )
            )
            .where(PostReaction.post_id == Post.id)
            .scalar_subquery()
        )
        stmt = stmt.order_by(popularity.desc() if order_desc else popularity.asc())
    stmt = stmt.order_by(
        Post.created_at.desc() if order_desc else Post.created_at.asc(),
        Post.id.desc() if order_desc else Post.id.asc(),
    )
    rows = (await db.scalars(stmt.offset(offset).limit(take))).all()
    return list(rows), total


async def _depth_of(db: AsyncSession, post: Post, root_id: uuid.UUID) -> int:
    """相对线程根的层级：根的直系回复为 1。"""
    depth = 0
    current = post
    seen: set[uuid.UUID] = set()
    while current.id not in seen:
        seen.add(current.id)
        if current.id == root_id or current.replied_post_id is None:
            break
        parent = await db.scalar(select(Post).where(Post.id == current.replied_post_id))
        if parent is None:
            break
        depth += 1
        current = parent
    return depth


async def threaded_replies(
    db: AsyncSession,
    *,
    parent_id: uuid.UUID,
    offset: int,
    take: int,
    base_url: str,
    viewer_id: uuid.UUID | None,
) -> tuple[list[dict[str, Any]], int]:
    rows, total = await list_replies(db, parent_id=parent_id, offset=offset, take=take)
    posts = await serialize_posts(db, rows, viewer_id, base_url)
    nodes = []
    for row, post in zip(rows, posts, strict=True):
        nodes.append(
            {
                "post": post,
                "depth": await _depth_of(db, row, await _root_id(db, row)),
                "parent_id": (
                    str(row.replied_post_id) if row.replied_post_id else None
                ),
            }
        )
    return nodes, total


async def _root_id(db: AsyncSession, post: Post) -> uuid.UUID:
    if post.threaded_post_id is not None:
        return post.threaded_post_id
    current = post
    seen: set[uuid.UUID] = set()
    while current.id not in seen:
        seen.add(current.id)
        if current.replied_post_id is None:
            return current.id
        parent = await db.scalar(select(Post).where(Post.id == current.replied_post_id))
        if parent is None:
            return current.id
        current = parent
    return current.id


async def thread_view(
    db: AsyncSession,
    *,
    post: Post,
    base_url: str,
    viewer_id: uuid.UUID | None,
) -> dict[str, Any]:
    ancestors: list[Post] = []
    current = post
    seen = {post.id}
    while True:
        if current.replied_post_id is None:
            break
        parent = await db.scalar(select(Post).where(Post.id == current.replied_post_id))
        if parent is None or parent.id in seen:
            break
        ancestors.append(parent)
        seen.add(parent.id)
        current = parent
    ancestors.reverse()

    from app.modules.posts.enrichment import reply_tree

    tree = reply_tree({post.id}, viewer_id)
    descendants = list(
        (
            await db.scalars(
                select(Post)
                .join(tree, tree.c.id == Post.id)
                .where(tree.c.depth > 0)
                .order_by(Post.created_at.asc(), Post.id)
                .limit(51)
            )
        ).all()
    )
    has_more = len(descendants) > 50
    descendants = descendants[:50]

    all_rows = [*ancestors, post, *descendants]
    posts = await serialize_posts(db, all_rows, viewer_id, base_url)
    by_id = {row.id: (row, data) for row, data in zip(all_rows, posts, strict=True)}

    depths = {
        row.id: await _depth_of(db, row, await _root_id(db, post)) for row in all_rows
    }

    def node(row: Post) -> dict[str, Any]:
        _, data = by_id[row.id]
        return {
            "post": data,
            "depth": depths[row.id],
            "parent_id": str(row.replied_post_id) if row.replied_post_id else None,
        }

    return {
        "ancestors": [node(row) for row in ancestors],
        "current": node(post),
        "descendants": [node(row) for row in descendants],
        "has_more": has_more,
    }


async def post_chain(
    db: AsyncSession, post: Post, base_url: str, viewer_id: uuid.UUID | None
) -> list[dict[str, Any]]:
    rows: list[Post] = [post]
    current = post
    seen = {post.id}
    while True:
        if current.chained_post_id is None:
            break
        parent = await db.scalar(select(Post).where(Post.id == current.chained_post_id))
        if parent is None or parent.id in seen:
            break
        seen.add(parent.id)
        rows.append(parent)
        current = parent
    return await serialize_posts(db, rows, viewer_id, base_url)


# ── 反应 / 收藏 / 转发 ───────────────────────────────────────────────


def _reaction_dict(row: PostReaction, author: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "symbol": row.symbol,
        "attitude": row.attitude,
        "post_id": str(row.post_id),
        "publisher_id": None,
        "publisher": None,
        "account_id": str(row.account_id),
        "account": author,
        "is_local": True,
        "fediverse_uri": None,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "deleted_at": None,
    }


async def add_reaction(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    post: Post,
    symbol: str,
) -> PostReaction:
    symbol = symbol.strip()
    if not symbol:
        raise BizError(CommonErr.INVALID_INPUT, "反应符号不能为空")
    row = await db.scalar(
        select(PostReaction).where(
            PostReaction.post_id == post.id,
            PostReaction.account_id == account_id,
            PostReaction.symbol == symbol,
        )
    )
    inserted = False
    if row is None:
        row = PostReaction(
            post_id=post.id,
            account_id=account_id,
            symbol=symbol,
            attitude=REACTION_ATTITUDE.get(symbol, 1),
        )
        db.add(row)
        try:
            await db.flush()
            inserted = True
        except IntegrityError:
            await db.rollback()
            row = await db.scalar(
                select(PostReaction).where(
                    PostReaction.post_id == post.id,
                    PostReaction.account_id == account_id,
                    PostReaction.symbol == symbol,
                )
            )
            if row is None:
                raise
    if inserted:
        await notify_watchers(db, post, account_id, "reactions")
    await db.commit()
    return row


async def remove_reactions(
    db: AsyncSession, *, account_id: uuid.UUID, post: Post
) -> None:
    await db.execute(
        delete(PostReaction).where(
            PostReaction.post_id == post.id,
            PostReaction.account_id == account_id,
        )
    )
    await db.commit()


@account_data
async def list_reactions(
    db: AsyncSession,
    *,
    post: Post,
    symbol: str | None,
    offset: int,
    take: int,
    base_url: str,
    order: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    stmt = select(PostReaction).where(PostReaction.post_id == post.id)
    if symbol:
        stmt = stmt.where(PostReaction.symbol == symbol)
    total = int(
        (await db.scalar(select(func.count()).select_from(stmt.subquery()))) or 0
    )
    if order not in (
        None,
        "date",
        "created_at",
        "asc",
        "oldest",
        "desc",
        "newest",
        "symbol",
    ):
        raise BizError(CommonErr.INVALID_INPUT, "不支持的反应排序")
    sort = (
        PostReaction.symbol.asc()
        if order == "symbol"
        else (
            PostReaction.created_at.asc()
            if order in ("asc", "oldest")
            else PostReaction.created_at.desc()
        )
    )
    rows = (
        await db.scalars(
            stmt.order_by(sort, PostReaction.id).offset(offset).limit(take)
        )
    ).all()
    snapshots = await get_user_snapshot_batch(
        db, user_ids=list({row.account_id for row in rows})
    )
    return [
        _reaction_dict(
            row,
            _account_dict(
                snapshots.get(row.account_id),
                row.account_id,
                timestamp=row.created_at,
                base_url=base_url,
            ),
        )
        for row in rows
    ], total


async def get_bookmark(
    db: AsyncSession, *, account_id: uuid.UUID, post: Post
) -> PostBookmark | None:
    return await db.scalar(
        select(PostBookmark).where(
            PostBookmark.post_id == post.id,
            PostBookmark.account_id == account_id,
        )
    )


async def set_bookmark(
    db: AsyncSession, *, account_id: uuid.UUID, post: Post
) -> PostBookmark:
    row = await get_bookmark(db, account_id=account_id, post=post)
    if row is None:
        row = PostBookmark(post_id=post.id, account_id=account_id)
        db.add(row)
        await db.commit()
    return row


async def unset_bookmark(
    db: AsyncSession, *, account_id: uuid.UUID, post: Post
) -> None:
    await db.execute(
        delete(PostBookmark).where(
            PostBookmark.post_id == post.id,
            PostBookmark.account_id == account_id,
        )
    )
    await db.commit()


async def list_bookmarks(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    offset: int,
    take: int,
    order: str | None = None,
) -> tuple[list[Post], int]:
    stmt = (
        select(Post)
        .join(PostBookmark, PostBookmark.post_id == Post.id)
        .where(
            PostBookmark.account_id == account_id,
            Post.deleted_at.is_(None),
            Post.drafted_at.is_(None),
        )
    )
    total = int(
        (await db.scalar(select(func.count()).select_from(stmt.subquery()))) or 0
    )
    if order not in (
        None,
        "date",
        "created_at",
        "asc",
        "oldest",
        "desc",
        "newest",
        "published_at",
        "popularity",
    ):
        raise BizError(CommonErr.INVALID_INPUT, "不支持的收藏排序")
    sort = (
        PostBookmark.created_at.asc()
        if order in ("asc", "oldest")
        else PostBookmark.created_at.desc()
    )
    if order == "published_at":
        sort = Post.published_at.desc()
    elif order == "popularity":
        score = (
            select(func.count())
            .select_from(PostReaction)
            .where(PostReaction.post_id == Post.id)
            .scalar_subquery()
        )
        sort = score.desc()
    rows = (
        await db.scalars(
            stmt.order_by(sort, PostBookmark.id).offset(offset).limit(take)
        )
    ).all()
    return list(rows), total


async def set_boost(
    db: AsyncSession, *, account_id: uuid.UUID, post: Post, on: bool
) -> None:
    if on:
        exists = await db.scalar(
            select(PostBoost).where(
                PostBoost.post_id == post.id,
                PostBoost.account_id == account_id,
            )
        )
        if exists is None:
            db.add(PostBoost(post_id=post.id, account_id=account_id))
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
        else:
            await db.commit()
    else:
        await db.execute(
            delete(PostBoost).where(
                PostBoost.post_id == post.id,
                PostBoost.account_id == account_id,
            )
        )
        await db.commit()


@account_data
async def list_boosts(
    db: AsyncSession,
    *,
    post: Post,
    offset: int,
    take: int,
    base_url: str,
) -> tuple[list[dict[str, Any]], int]:
    stmt = select(PostBoost).where(PostBoost.post_id == post.id)
    total = int(
        (await db.scalar(select(func.count()).select_from(stmt.subquery()))) or 0
    )
    rows = (
        await db.scalars(
            stmt.order_by(PostBoost.boosted_at.desc()).offset(offset).limit(take)
        )
    ).all()
    snapshots = await get_user_snapshot_batch(
        db, user_ids=list({row.account_id for row in rows})
    )
    return [
        {
            "id": str(row.id),
            "post_id": str(row.post_id),
            "publisher_id": None,
            "publisher": None,
            "account_id": str(row.account_id),
            "account": _account_dict(
                snapshots.get(row.account_id),
                row.account_id,
                timestamp=row.boosted_at,
                base_url=base_url,
            ),
            "boosted_at": row.boosted_at,
            "activity_pub_uri": None,
            "web_url": None,
        }
        for row in rows
    ], total


async def list_forwards(
    db: AsyncSession, *, post: Post, offset: int, take: int
) -> tuple[list[Post], int]:
    stmt = select(Post).where(
        Post.forwarded_post_id == post.id,
        Post.deleted_at.is_(None),
        Post.drafted_at.is_(None),
    )
    total = int(
        (await db.scalar(select(func.count()).select_from(stmt.subquery()))) or 0
    )
    rows = (
        await db.scalars(
            stmt.order_by(Post.created_at.desc()).offset(offset).limit(take)
        )
    ).all()
    return list(rows), total


# ── 精选 / 分类 / 标签 / 订阅 ────────────────────────────────────────


async def list_featured(db: AsyncSession) -> list[Post]:
    rows = (
        await db.scalars(
            select(Post)
            .join(PostFeatured, PostFeatured.post_id == Post.id)
            .where(
                Post.deleted_at.is_(None),
                Post.drafted_at.is_(None),
                Post.published_at.is_not(None),
                Post.published_at <= now_iso(),
                Post.visibility == 0,
            )
            .order_by(PostFeatured.featured_at.desc())
            .limit(20)
        )
    ).all()
    return list(rows)


async def feature_post(db: AsyncSession, *, post: Post, featured: bool) -> None:
    if featured and (
        post.visibility != 0
        or post.drafted_at is not None
        or post.published_at is None
        or post.published_at > now_iso()
    ):
        raise BizError(CommonErr.INVALID_INPUT, "仅可精选已公开发布的帖子")
    await db.execute(
        select(
            func.pg_catalog.pg_advisory_xact_lock(
                func.pg_catalog.hashtextextended(f"feature:{post.id}", 0)
            )
        )
    )
    if featured:
        exists = await db.scalar(
            select(PostFeatured).where(PostFeatured.post_id == post.id)
        )
        if exists is None:
            awarded = settings.featured_post_reward
            already_awarded = await points_port.awarded_scores(db, [post.id])
            if awarded and str(post.id) not in already_awarded:
                await points_port.reward(
                    db,
                    post.account_id,
                    awarded,
                    "帖子精选奖励",
                    "post_featured",
                    str(post.id),
                )
            db.add(
                PostFeatured(post_id=post.id, featured_at=now_iso(), social_credits=0)
            )
            await points_port.enqueue_event(
                db, post.account_id, "featured", str(post.id)
            )
    else:
        await db.execute(delete(PostFeatured).where(PostFeatured.post_id == post.id))
    await db.flush()


async def list_categories(
    db: AsyncSession, *, order: str, offset: int, take: int
) -> tuple[list[dict[str, Any]], int]:
    rows = (await db.scalars(select(PostCategory))).all()
    usage = await _category_usage(db)
    items = [
        {**_category_dict(row.slug, row.name), "usage": usage.get(row.slug, 0)}
        for row in rows
    ]
    items.sort(
        key=lambda item: (
            -item["usage"] if order in ("usage", "popularity") else 0,
            item["slug"],
        )
    )
    return items[offset : offset + take], len(items)


async def _category_usage(db: AsyncSession) -> dict[str, int]:
    rows = (
        await db.execute(
            select(Post.categories).where(
                Post.deleted_at.is_(None), Post.drafted_at.is_(None)
            )
        )
    ).all()
    usage: dict[str, int] = {}
    for (categories,) in rows:
        for slug in categories or []:
            usage[slug] = usage.get(slug, 0) + 1
    return usage


async def get_category(db: AsyncSession, slug: str) -> dict[str, Any]:
    row = await db.scalar(select(PostCategory).where(PostCategory.slug == slug))
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "分类不存在")
    usage = await _category_usage(db)
    return {**_category_dict(row.slug, row.name), "usage": usage.get(slug, 0)}


async def list_tags(
    db: AsyncSession,
    *,
    order: str,
    offset: int,
    take: int,
    query: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    rows = (await db.scalars(select(PostTag))).all()
    usage = await _tag_usage(db)
    items: list[dict[str, Any]] = [
        {
            "id": str(row.id),
            "slug": row.slug,
            "name": row.name,
            "description": row.description,
            "owner_publisher_id": (
                str(row.owner_organization_id)
                if row.owner_organization_id is not None
                else None
            ),
            "owner_publisher": None,
            "is_protected": row.is_protected,
            "is_event": row.is_event,
            "event_ends_at": row.event_ends_at,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
            "posts": [],
            "usage": usage.get(row.slug, 0),
        }
        for row in rows
    ]
    seen = {item["slug"] for item in items}
    items.extend(
        {**_tag_dict(slug), "usage": count}
        for slug, count in usage.items()
        if slug not in seen
    )
    # 桌面的发帖标签联想把当前输入当 query 传进来；只保留 name/slug 命中项。
    needle = (query or "").strip().lower()
    if needle:
        items = [
            item
            for item in items
            if needle in (item["slug"] or "").lower()
            or needle in (item["name"] or "").lower()
        ]
    items.sort(
        key=lambda item: (
            -item["usage"] if order in ("usage", "popularity") else 0,
            item["slug"],
        )
    )
    return items[offset : offset + take], len(items)


async def _tag_usage(db: AsyncSession) -> dict[str, int]:
    rows = (
        await db.execute(
            select(Post.tags).where(
                Post.deleted_at.is_(None), Post.drafted_at.is_(None)
            )
        )
    ).all()
    usage: dict[str, int] = {}
    for (tags,) in rows:
        for slug in tags or []:
            usage[slug] = usage.get(slug, 0) + 1
    return usage


def _subscription_dict(row: PostSubscription) -> dict[str, Any]:
    category = (
        _category_dict(row.target_id, None) if row.kind == SUB_KIND_CATEGORY else None
    )
    tag = _tag_dict(row.target_id) if row.kind == SUB_KIND_TAG else None
    collection = None
    if row.kind == SUB_KIND_COLLECTION:
        collection = {"id": row.target_id, "slug": row.target_id}
    return {
        "id": str(row.id),
        "account_id": str(row.account_id),
        "category_id": row.target_id if row.kind == SUB_KIND_CATEGORY else None,
        "category": category,
        "tag_id": row.target_id if row.kind == SUB_KIND_TAG else None,
        "tag": tag,
        "collection_id": (row.target_id if row.kind == SUB_KIND_COLLECTION else None),
        "collection": collection,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "deleted_at": None,
    }


async def get_subscription(
    db: AsyncSession, *, account_id: uuid.UUID, kind: str, target: str
) -> dict[str, Any] | None:
    row = await db.scalar(
        select(PostSubscription).where(
            PostSubscription.account_id == account_id,
            PostSubscription.kind == kind,
            PostSubscription.target_id == target,
        )
    )
    return _subscription_dict(row) if row is not None else None


async def set_subscription(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    kind: str,
    target: str,
    on: bool,
) -> None:
    if on:
        exists = await db.scalar(
            select(PostSubscription).where(
                PostSubscription.account_id == account_id,
                PostSubscription.kind == kind,
                PostSubscription.target_id == target,
            )
        )
        if exists is None:
            db.add(PostSubscription(account_id=account_id, kind=kind, target_id=target))
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
    else:
        await db.execute(
            delete(PostSubscription).where(
                PostSubscription.account_id == account_id,
                PostSubscription.kind == kind,
                PostSubscription.target_id == target,
            )
        )
        await db.commit()


async def category_subscriptions(
    db: AsyncSession, *, account_id: uuid.UUID
) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(PostSubscription).where(
                PostSubscription.account_id == account_id,
                PostSubscription.kind == SUB_KIND_CATEGORY,
            )
        )
    ).all()
    return [_subscription_dict(row) for row in rows]


# ── 合集 ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CollectionOwner:
    """合集归属：个人账号或组织（二选一）。"""

    account_id: uuid.UUID | None = None
    organization_id: uuid.UUID | None = None

    def clause(self) -> Any:
        if self.organization_id is not None:
            return PostCollection.organization_id == self.organization_id
        return and_(
            PostCollection.account_id == self.account_id,
            PostCollection.organization_id.is_(None),
        )

    def columns(self) -> dict[str, uuid.UUID | None]:
        return {
            "organization_id": self.organization_id,
            "account_id": self.account_id,
        }


def collection_owner_for_post(post: Post) -> CollectionOwner:
    if post.organization_id is not None:
        return CollectionOwner(organization_id=post.organization_id)
    return CollectionOwner(account_id=post.account_id)


async def owner_for_write(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    organization_name: str | None,
) -> CollectionOwner:
    if organization_name:
        organization = await require_organization(db, organization_name, account_id)
        return CollectionOwner(organization_id=organization.id)
    return CollectionOwner(account_id=account_id)


async def _collection_of(
    db: AsyncSession, owner: CollectionOwner, slug: str
) -> PostCollection:
    row = await db.scalar(
        select(PostCollection).where(
            owner.clause(),
            PostCollection.slug == slug,
            PostCollection.deleted_at.is_(None),
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "合集不存在")
    return row


async def list_collections(
    db: AsyncSession, owner: CollectionOwner
) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(PostCollection)
            .where(owner.clause(), PostCollection.deleted_at.is_(None))
            .order_by(PostCollection.created_at.asc())
        )
    ).all()
    return [_collection_dict(row) for row in rows]


async def create_collection(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    organization_name: str | None,
    payload: Any,
) -> dict[str, Any]:
    owner = await owner_for_write(
        db, account_id=account_id, organization_name=organization_name
    )
    slug = payload.slug.strip().lower()
    if not slug:
        raise BizError(CommonErr.INVALID_INPUT, "合集 slug 不能为空")
    row = PostCollection(
        **owner.columns(),
        slug=slug,
        name=payload.name,
        description=payload.description,
        icon_id=_parse_uuid(payload.icon_id),
        background_id=_parse_uuid(payload.background_id),
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise BizError(CommonErr.CONFLICT, "该合集 slug 已存在") from None
    return _collection_dict(row)


async def update_collection(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    organization_name: str | None,
    slug: str,
    payload: Any,
) -> dict[str, Any]:
    owner = await owner_for_write(
        db, account_id=account_id, organization_name=organization_name
    )
    row = await _collection_of(db, owner, slug)
    for field in ("name", "description"):
        value = getattr(payload, field, None)
        if value is not None or field in payload.model_fields_set:
            setattr(row, field, value)
    if payload.icon_id is not None:
        row.icon_id = _parse_uuid(payload.icon_id)
    if payload.background_id is not None:
        row.background_id = _parse_uuid(payload.background_id)
    await db.commit()
    return _collection_dict(row)


async def delete_collection(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    organization_name: str | None,
    slug: str,
) -> None:
    owner = await owner_for_write(
        db, account_id=account_id, organization_name=organization_name
    )
    row = await _collection_of(db, owner, slug)
    row.deleted_at = now_iso()
    await db.execute(
        delete(PostCollectionItem).where(PostCollectionItem.collection_id == row.id)
    )
    await db.commit()


async def attach_collections(
    db: AsyncSession,
    owner: CollectionOwner,
    post: Post,
    collection_ids: list[str] | None,
) -> None:
    if not collection_ids:
        return
    ids = [cid for cid in (_parse_uuid(value) for value in collection_ids) if cid]
    if not ids:
        return
    owned = (
        await db.scalars(
            select(PostCollection.id).where(
                PostCollection.id.in_(ids),
                owner.clause(),
                PostCollection.deleted_at.is_(None),
            )
        )
    ).all()
    for collection_id in owned:
        exists = await db.scalar(
            select(PostCollectionItem).where(
                PostCollectionItem.collection_id == collection_id,
                PostCollectionItem.post_id == post.id,
            )
        )
        if exists is None:
            db.add(PostCollectionItem(collection_id=collection_id, post_id=post.id))


async def collection_posts(
    db: AsyncSession,
    *,
    owner: CollectionOwner,
    slug: str,
    offset: int,
    take: int,
) -> tuple[list[Post], int]:
    collection = await _collection_of(db, owner, slug)
    stmt = (
        select(Post)
        .join(
            PostCollectionItem,
            PostCollectionItem.post_id == Post.id,
        )
        .where(
            PostCollectionItem.collection_id == collection.id,
            Post.deleted_at.is_(None),
            Post.drafted_at.is_(None),
        )
    )
    total = int(
        (await db.scalar(select(func.count()).select_from(stmt.subquery()))) or 0
    )
    rows = (
        await db.scalars(
            stmt.order_by(PostCollectionItem.position.asc(), Post.created_at.desc())
            .offset(offset)
            .limit(take)
        )
    ).all()
    return list(rows), total


async def add_collection_posts(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    organization_name: str | None,
    slug: str,
    post_ids: list[str],
    remove: bool,
) -> None:
    owner = await owner_for_write(
        db, account_id=account_id, organization_name=organization_name
    )
    collection = await _collection_of(db, owner, slug)
    ids = [pid for pid in (_parse_uuid(value) for value in post_ids) if pid]
    if not ids:
        return
    if remove:
        await db.execute(
            delete(PostCollectionItem).where(
                PostCollectionItem.collection_id == collection.id,
                PostCollectionItem.post_id.in_(ids),
            )
        )
    else:
        max_pos = await db.scalar(
            select(func.coalesce(func.max(PostCollectionItem.position), 0)).where(
                PostCollectionItem.collection_id == collection.id
            )
        )
        position = int(max_pos or 0)
        existing = set(
            (
                await db.scalars(
                    select(PostCollectionItem.post_id).where(
                        PostCollectionItem.collection_id == collection.id,
                        PostCollectionItem.post_id.in_(ids),
                    )
                )
            ).all()
        )
        for post_id in ids:
            if post_id in existing:
                continue
            position += 1
            db.add(
                PostCollectionItem(
                    collection_id=collection.id,
                    post_id=post_id,
                    position=position,
                )
            )
    await db.commit()


async def reorder_collection(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    organization_name: str | None,
    slug: str,
    post_ids: list[str],
) -> None:
    owner = await owner_for_write(
        db, account_id=account_id, organization_name=organization_name
    )
    collection = await _collection_of(db, owner, slug)
    ids = [pid for pid in (_parse_uuid(value) for value in post_ids) if pid]
    for position, post_id in enumerate(ids):
        await db.execute(
            update(PostCollectionItem)
            .where(
                PostCollectionItem.collection_id == collection.id,
                PostCollectionItem.post_id == post_id,
            )
            .values(position=position)
        )
    await db.commit()


async def collection_neighbor(
    db: AsyncSession,
    *,
    owner: CollectionOwner,
    slug: str,
    post_id: uuid.UUID,
    direction: str,
) -> Post:
    rows, _ = await collection_posts(db, owner=owner, slug=slug, offset=0, take=1000)
    ids = [row.id for row in rows]
    if post_id not in ids:
        raise BizError(CommonErr.NOT_FOUND, "帖子不在该合集中")
    index = ids.index(post_id)
    target = index + (1 if direction == "next" else -1)
    if target < 0 or target >= len(ids):
        raise BizError(CommonErr.NOT_FOUND, "没有相邻帖子")
    return rows[target]


# ── 批量 ──────────────────────────────────────────────────────────────


async def batch_delete(
    db: AsyncSession, *, account_id: uuid.UUID, post_ids: list[str]
) -> None:
    ids = [pid for pid in (_parse_uuid(value) for value in post_ids) if pid]
    if not ids:
        return
    rows = (
        await db.scalars(
            select(Post).where(Post.id.in_(ids), Post.deleted_at.is_(None))
        )
    ).all()
    for row in rows:
        await require_author(db, row, account_id)
        row.deleted_at = now_iso()
    await db.commit()


async def batch_visibility(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    payload: BatchVisibility,
) -> None:
    ids = [pid for pid in (_parse_uuid(value) for value in payload.post_ids) if pid]
    if not ids:
        return
    rows = (
        await db.scalars(
            select(Post).where(Post.id.in_(ids), Post.deleted_at.is_(None))
        )
    ).all()
    for row in rows:
        await require_author(db, row, account_id)
        row.visibility = payload.visibility
        if payload.drafted_at is not None:
            row.drafted_at = payload.drafted_at
        if payload.published_at is not None:
            row.published_at = payload.published_at
    await db.commit()


async def organization_posts(
    db: AsyncSession, *, organization: Organization, offset: int, take: int
) -> tuple[list[Post], int]:
    return await list_posts(
        db,
        offset=offset,
        take=take,
        organization_id=organization.id,
        replies=False,
        pinned=None,
        type_=None,
        tags=None,
        categories=None,
        query=None,
        media=None,
        period_start=None,
        period_end=None,
    )


async def my_drafts(db: AsyncSession, account_id: uuid.UUID) -> list[Post]:
    rows = (
        await db.scalars(
            select(Post)
            .where(
                Post.account_id == account_id,
                Post.drafted_at.is_not(None),
                Post.deleted_at.is_(None),
            )
            .order_by(Post.updated_at.desc())
        )
    ).all()
    return list(rows)


WATCH_SOURCES = ("bookmark", "reaction", "reply")
WATCH_EVENTS = ("reactions", "replies", "chains", "forwards", "edits")


async def watch_preferences(
    db: AsyncSession, account_id: uuid.UUID
) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(PostWatchPreference)
            .where(PostWatchPreference.account_id == account_id)
            .execution_options(populate_existing=True)
        )
    ).all()
    by_source = {row.source: row for row in rows}
    return [
        {
            "source": source,
            **{
                f"notify_{event}": getattr(
                    by_source.get(source), f"notify_{event}", True
                )
                for event in WATCH_EVENTS
            },
        }
        for source in WATCH_SOURCES
    ]


async def update_watch_preferences(
    db: AsyncSession, account_id: uuid.UUID, payload: WatchUpdate
) -> list[dict[str, Any]]:
    for source in WATCH_SOURCES:
        filters = getattr(payload, source)
        if filters is None:
            continue
        values = {f"notify_{key}": value for key, value in filters.model_dump().items()}
        stmt = insert(PostWatchPreference).values(
            account_id=account_id, source=source, **values
        )
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=[
                    PostWatchPreference.account_id,
                    PostWatchPreference.source,
                ],
                set_=values,
            )
        )
    await db.commit()
    return await watch_preferences(db, account_id)


async def notify_watchers(
    db: AsyncSession, post: Post, actor_id: uuid.UUID, event: str
) -> None:
    """每个命中的来源独立授权；任一开启即通知一次，排除操作者和不可见帖子。"""
    if (
        post.deleted_at is not None
        or post.drafted_at is not None
        or post.published_at is None
        or post.visibility != VISIBILITY_PUBLIC
        or post.published_at > now_iso()
    ):
        return
    sources = {
        "bookmark": select(PostBookmark.account_id).where(
            PostBookmark.post_id == post.id
        ),
        "reaction": select(PostReaction.account_id).where(
            PostReaction.post_id == post.id
        ),
        "reply": select(Post.account_id).where(
            Post.replied_post_id == post.id,
            Post.deleted_at.is_(None),
            Post.drafted_at.is_(None),
            Post.published_at.is_not(None),
        ),
    }
    recipients: set[uuid.UUID] = set()
    flag = getattr(PostWatchPreference, f"notify_{event}")
    for source, stmt in sources.items():
        candidates = stmt.subquery()
        rows = await db.scalars(
            select(candidates.c.account_id)
            .outerjoin(
                PostWatchPreference,
                (PostWatchPreference.account_id == candidates.c.account_id)
                & (PostWatchPreference.source == source),
            )
            .where(or_(flag.is_(None), flag.is_(True)))
        )
        recipients.update(rows)
    recipients.discard(actor_id)
    for user_id in sorted(recipients):
        await notification_port.create_and_dispatch(
            db,
            user_id=user_id,
            type=notification_port.type_value("POST_WATCH_ACTIVITY"),
            actor_id=actor_id,
            target_id=post.id,
            payload={
                "post_id": str(post.id),
                "actor_id": str(actor_id),
                "url": f"/posts/{post.id}",
                "title": post.title or "帖子有新动态",
                "event": event,
            },
        )


async def _notify_post_links(db: AsyncSession, post: Post, actor_id: uuid.UUID) -> None:
    if (
        post.drafted_at is not None
        or post.published_at is None
        or post.visibility != VISIBILITY_PUBLIC
        or post.published_at > now_iso()
    ):
        return
    for parent_id, event in (
        (post.replied_post_id, "replies"),
        (post.chained_post_id, "chains"),
        (post.forwarded_post_id, "forwards"),
    ):
        if parent_id is not None:
            parent = await db.get(Post, parent_id)
            if parent is not None:
                await notify_watchers(db, parent, actor_id, event)


async def organization_subscription_post_stats(
    db: AsyncSession, account_id: uuid.UUID
) -> dict[uuid.UUID, tuple[datetime.datetime | None, bool]]:
    """订阅组织的最新发帖时间与是否有未读（供订阅条排序）。"""
    rows = (
        await db.execute(
            select(
                OrganizationSubscription.organization_id,
                OrganizationSubscription.last_read_at,
            ).where(
                OrganizationSubscription.account_id == account_id,
                OrganizationSubscription.ended_at.is_(None),
            )
        )
    ).all()
    if not rows:
        return {}
    organization_ids = [organization_id for organization_id, _ in rows]
    latest_rows = (
        await db.execute(
            select(Post.organization_id, func.max(Post.published_at))
            .where(
                Post.organization_id.in_(organization_ids),
                Post.deleted_at.is_(None),
                Post.drafted_at.is_(None),
                Post.published_at.is_not(None),
            )
            .group_by(Post.organization_id)
        )
    ).all()
    latest = {organization_id: at for organization_id, at in latest_rows}
    result: dict[uuid.UUID, tuple[datetime.datetime | None, bool]] = {}
    for organization_id, last_read_at in rows:
        latest_at = latest.get(organization_id)
        has_new = latest_at is not None and (
            last_read_at is None or latest_at > last_read_at
        )
        result[organization_id] = (latest_at, has_new)
    return result


async def autocomplete(
    db: AsyncSession, content: str, base_url: str
) -> list[dict[str, Any]]:
    """账号/发布者提及与表情、贴纸短码联想。"""
    from app.modules.stickers import autocomplete_stickers
    from app.ports.chat_identity import search_users

    token = (content or "").strip()
    if token.startswith(":"):
        return await autocomplete_stickers(db, token[1:].rstrip(":"))
    if not token.startswith("@"):
        return []
    prefix = token[1:]
    if not prefix or len(prefix) > 64:
        return []
    users = await search_users(db, prefix, limit=10)
    from app.ports.accounts import account_profiles

    profiles = await account_profiles(
        db, [uuid.UUID(str(u["user_id"])) for u in users], base_url
    )
    accounts = [
        {
            "type": "user",
            "keyword": f"@{user['username']}",
            "data": profiles[uuid.UUID(str(user["user_id"]))],
        }
        for user in users
    ]
    organizations = (
        await db.scalars(
            select(Organization)
            .where(
                Organization.name.ilike(f"{prefix}%"),
                Organization.deleted_at.is_(None),
            )
            .order_by(Organization.name)
            .limit(10)
        )
    ).all()
    return accounts + [
        {
            "type": "publisher",
            "keyword": f"@{organization.name}",
            "data": _publisher_dict(organization, None, base_url),
        }
        for organization in organizations
    ]


async def publishing_settings(
    db: AsyncSession, account_id: uuid.UUID
) -> dict[str, Any]:
    """默认署名设置：个人账号直接作为署名者（个人标识 = 账号 id）。"""
    del db
    now = datetime.datetime.now(datetime.UTC)
    publisher_id = str(account_id)
    return {
        "id": str(account_id),
        "account_id": str(account_id),
        "default_posting_publisher_id": publisher_id,
        "default_reply_publisher_id": publisher_id,
        "default_fediverse_publisher_id": None,
        "created_at": now,
        "updated_at": None,
    }


async def _get_or_create_signal(
    db: AsyncSession,
    account_id: uuid.UUID,
    kind: str,
    reference_id: str,
) -> DiscoverySignal:
    signal = await db.scalar(
        select(DiscoverySignal).where(
            DiscoverySignal.account_id == account_id,
            DiscoverySignal.kind == kind,
            DiscoverySignal.reference_id == reference_id,
        )
    )
    if signal is None:
        signal = DiscoverySignal(
            account_id=account_id,
            kind=kind,
            reference_id=reference_id,
            label=reference_id,
            score=0.0,
            interaction_count=0,
            last_signal_type="",
            uninterested=False,
        )
        db.add(signal)
    return signal


@account_data
async def discovery_profile(
    db: AsyncSession, account_id: uuid.UUID, base_url: str = ""
) -> dict[str, Any]:
    signals = (
        await db.scalars(
            select(DiscoverySignal)
            .where(DiscoverySignal.account_id == account_id)
            .order_by(DiscoverySignal.score.desc())
        )
    ).all()
    interests = [
        {
            "kind": s.kind,
            "reference_id": s.reference_id,
            "label": s.label or s.reference_id,
            "score": s.score,
            "interaction_count": s.interaction_count,
            "last_interacted_at": s.updated_at,
            "last_signal_type": s.last_signal_type,
        }
        for s in signals
        if not s.uninterested and s.score > 0
    ]
    suppressed = [
        {"kind": s.kind, "reference_id": s.reference_id}
        for s in signals
        if s.uninterested
    ]
    from app.modules.posts.discovery import suggestions

    recommended = await suggestions(db, account_id, signals, base_url)
    return {
        "generated_at": datetime.datetime.now(datetime.UTC),
        "interests": interests,
        **recommended,
        "suppressed": suppressed,
    }


async def discovery_feedback(
    db: AsyncSession,
    account_id: uuid.UUID,
    *,
    kind: str,
    reference_id: str,
    feedback: str,
    reason: str | None,
    suppress: bool | None,
) -> None:
    signal = await _get_or_create_signal(db, account_id, kind, reference_id)
    # 正反馈加分、负反馈减分；具体幅度按反馈别名收敛在 ±1，避免单次点击主导画像。
    delta = -1.0 if feedback in {"bad", "negative", "not_interested", "less"} else 1.0
    signal.score = round(signal.score + delta, 4)
    signal.interaction_count += 1
    signal.last_signal_type = feedback
    if reason:
        signal.label = signal.label or reference_id
    if suppress is not None:
        signal.uninterested = suppress
    await db.flush()


async def discovery_weight(
    db: AsyncSession,
    account_id: uuid.UUID,
    *,
    kind: str,
    reference_id: str,
    score_delta: float,
    interaction_count: int,
    signal_type: str | None,
) -> None:
    signal = await _get_or_create_signal(db, account_id, kind, reference_id)
    signal.score = round(signal.score + score_delta, 4)
    signal.interaction_count += max(interaction_count, 0)
    if signal_type:
        signal.last_signal_type = signal_type
    await db.flush()


async def discovery_uninterested(
    db: AsyncSession,
    account_id: uuid.UUID,
    *,
    kind: str,
    reference_id: str,
    uninterested: bool,
) -> None:
    signal = await _get_or_create_signal(db, account_id, kind, reference_id)
    signal.uninterested = uninterested
    await db.flush()


async def discovery_reset(db: AsyncSession, account_id: uuid.UUID) -> None:
    await db.execute(
        delete(DiscoverySignal).where(DiscoverySignal.account_id == account_id)
    )
    await db.flush()
