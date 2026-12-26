"""批量补全帖子中的标签、分类、精选和链条，避免每帖逐项查询。"""

import uuid
from typing import Any

from sqlalchemy import all_, func, literal, or_, select
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import now_iso
from app.modules.organizations.models import Organization, PostTag
from app.modules.posts.models import Post, PostCategory, PostFeatured


def published() -> tuple[Any, ...]:
    return (
        Post.deleted_at.is_(None),
        Post.drafted_at.is_(None),
        Post.published_at.is_not(None),
        Post.published_at <= now_iso(),
    )


def reply_tree(ids: set[uuid.UUID], viewer_id: uuid.UUID | None) -> Any:
    tree = (
        select(
            Post.id.label("origin"),
            Post.id.label("id"),
            literal(0).label("depth"),
            array([Post.id]).label("path"),
        )
        .where(Post.id.in_(ids))
        .cte(recursive=True)
    )
    return tree.union_all(
        select(tree.c.origin, Post.id, tree.c.depth + 1, tree.c.path + array([Post.id]))
        .join(tree, Post.replied_post_id == tree.c.id)
        .where(
            *published(),
            or_(Post.visibility == 0, Post.account_id == viewer_id),
            Post.id != all_(tree.c.path),
        )
    )


async def enrich_posts(
    db: AsyncSession,
    rows: list[Post],
    values: list[dict[str, Any]],
    viewer_id: uuid.UUID | None,
    base_url: str,
    *,
    include_chains: bool,
) -> None:
    from app.modules.posts.service import (
        _category_dict,
        _publisher_dict,
        _tag_dict,
        serialize_posts,
    )

    ids = {r.id for r in rows}
    by_id = {r.id: r for r in rows}
    tags = {
        t.slug: t
        for t in (
            await db.scalars(
                select(PostTag).where(
                    PostTag.slug.in_({t for r in rows for t in r.tags or []})
                )
            )
        ).all()
    }
    categories = {
        c.slug: c
        for c in (
            await db.scalars(
                select(PostCategory).where(
                    PostCategory.slug.in_({c for r in rows for c in r.categories or []})
                )
            )
        ).all()
    }
    owners = {
        o.id: o
        for o in (
            await db.scalars(
                select(Organization).where(
                    Organization.id.in_(
                        {
                            t.owner_organization_id
                            for t in tags.values()
                            if t.owner_organization_id
                        }
                    ),
                    Organization.deleted_at.is_(None),
                )
            )
        ).all()
    }
    featured = {
        f.post_id: f
        for f in (
            await db.scalars(select(PostFeatured).where(PostFeatured.post_id.in_(ids)))
        ).all()
    }
    tree = reply_tree(ids, viewer_id)
    threaded = dict(
        (
            await db.execute(
                select(tree.c.origin, func.count())
                .where(tree.c.depth > 0)
                .group_by(tree.c.origin)
            )
        ).all()
    )
    replies = dict(
        (
            await db.execute(
                select(tree.c.origin, func.count())
                .where(tree.c.depth == 1)
                .group_by(tree.c.origin)
            )
        ).all()
    )
    chains = dict(
        (
            await db.execute(
                select(Post.chained_post_id, func.count())
                .where(
                    Post.chained_post_id.in_(ids),
                    *published(),
                    or_(Post.visibility == 0, Post.account_id == viewer_id),
                )
                .group_by(Post.chained_post_id)
            )
        ).all()
    )
    children: dict[str, list[dict[str, Any]]] = {}
    if include_chains:
        child_rows = list(
            (
                await db.scalars(
                    select(Post)
                    .where(
                        Post.chained_post_id.in_(ids),
                        *published(),
                        or_(Post.visibility == 0, Post.account_id == viewer_id),
                    )
                    .order_by(Post.created_at, Post.id)
                )
            ).all()
        )
        serialized = await serialize_posts(
            db, child_rows, viewer_id, base_url, _include_chains=False
        )
        for row, value in zip(child_rows, serialized, strict=True):
            children.setdefault(str(row.chained_post_id), []).append(value)
    tag_usage: dict[str, int] = {}
    category_usage: dict[str, int] = {}
    wanted_tags = {t for row in rows for t in row.tags or []}
    wanted_categories = {c for row in rows for c in row.categories or []}
    usage_conditions = [Post.tags.contains([t]) for t in wanted_tags]
    usage_conditions.extend(Post.categories.contains([c]) for c in wanted_categories)
    usage_rows = (
        (
            await db.execute(
                select(Post.tags, Post.categories).where(
                    *published(), Post.visibility == 0, or_(*usage_conditions)
                )
            )
        ).all()
        if usage_conditions
        else []
    )
    for used_tags, used_categories in usage_rows:
        for slug in set(used_tags or []):
            tag_usage[slug] = tag_usage.get(slug, 0) + 1
        for slug in set(used_categories or []):
            category_usage[slug] = category_usage.get(slug, 0) + 1
    from app.ports import points

    awards = await points.awarded_scores(db, list(by_id))
    for value in values:
        value["awarded_score"] = awards.get(value["id"], 0)
        row = by_id[uuid.UUID(value["id"])]
        value["tags"] = []
        for slug in row.tags or []:
            tag = tags.get(slug)
            data = _tag_dict(slug)
            if tag:
                owner = owners.get(tag.owner_organization_id)
                data.update(
                    id=str(tag.id),
                    name=tag.name,
                    description=tag.description,
                    owner_publisher_id=str(tag.owner_organization_id)
                    if tag.owner_organization_id
                    else None,
                    owner_publisher=_publisher_dict(owner, None, base_url)
                    if owner
                    else None,
                    is_protected=tag.is_protected,
                    is_event=tag.is_event,
                    event_ends_at=tag.event_ends_at,
                    created_at=tag.created_at,
                    updated_at=tag.updated_at,
                )
            data["usage"] = tag_usage.get(slug, 0)
            value["tags"].append(data)
        value["categories"] = [
            {
                **_category_dict(
                    slug, categories[slug].name if slug in categories else None
                ),
                "usage": category_usage.get(slug, 0),
            }
            for slug in row.categories or []
        ]
        value["replies_count"] = int(replies.get(row.id, 0))
        value["threaded_replies_count"] = int(threaded.get(row.id, 0))
        value["chained_count"] = int(chains.get(row.id, 0))
        value["chained_posts"] = children.get(str(row.id), [])
        f = featured.get(row.id)
        value["featured_records"] = (
            [
                {
                    "id": str(f.id),
                    "post_id": str(f.post_id),
                    "featured_at": f.featured_at,
                    "social_credits": f.social_credits,
                    "created_at": f.created_at,
                    "updated_at": f.updated_at,
                    "deleted_at": None,
                }
            ]
            if f
            else []
        )
