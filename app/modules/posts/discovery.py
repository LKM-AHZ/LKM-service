"""按公开内容活跃度与兴趣信号推荐，排除本人、已关注和屏蔽目标。"""

import math
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import now_iso
from app.modules.organizations.models import (
    ROLE_OWNER,
    SUB_ACCEPTED,
    Organization,
    OrganizationMember,
    OrganizationSubscription,
)
from app.modules.posts.enrichment import published
from app.modules.posts.models import DiscoverySignal, Post
from app.ports import chat_identity, content, interaction
from app.ports.snapshot import get_user_snapshot_batch


async def suggestions(
    db: AsyncSession,
    account_id: uuid.UUID,
    signals: Sequence[DiscoverySignal],
    base_url: str,
) -> dict[str, Any]:
    from app.modules.posts.service import _account_dict, _publisher_dict

    signal_map = {(s.kind, s.reference_id): s for s in signals}
    hidden = set(await interaction.get_hidden_author_ids(db, account_id)) | {account_id}
    followed = set(await interaction.get_following_ids(db, account_id))
    subscribed = set(
        (
            await db.scalars(
                select(OrganizationSubscription.organization_id).where(
                    OrganizationSubscription.account_id == account_id,
                    OrganizationSubscription.state == SUB_ACCEPTED,
                    OrganizationSubscription.ended_at.is_(None),
                )
            )
        ).all()
    )
    posts = (
        await db.scalars(
            select(Post)
            .where(*published(), Post.visibility == 0, Post.account_id.not_in(hidden))
            .order_by(Post.published_at.desc(), Post.id.desc())
            .limit(1000)
        )
    ).all()
    publisher_scores: dict[uuid.UUID, float] = {}
    author_scores: dict[uuid.UUID, float] = {}
    for post in posts:
        boost = 1.0
        for kind, refs in [
            ("tag", post.tags or []),
            ("category", post.categories or []),
        ]:
            for ref in refs:
                signal = signal_map.get((kind, ref))
                if signal:
                    boost += max(-1.0, min(signal.score, 20.0))
        boost = max(0.0, boost)
        if post.organization_id is not None:
            publisher_scores[post.organization_id] = (
                publisher_scores.get(post.organization_id, 0) + boost
            )
        author_scores[post.account_id] = author_scores.get(post.account_id, 0) + boost
    organizations = (
        await db.scalars(
            select(Organization)
            .where(Organization.deleted_at.is_(None))
            .order_by(Organization.created_at.desc())
            .limit(500)
        )
    ).all()
    owners = dict(
        (
            await db.execute(
                select(
                    OrganizationMember.organization_id,
                    OrganizationMember.account_id,
                ).where(
                    OrganizationMember.role == ROLE_OWNER,
                    OrganizationMember.joined_at.is_not(None),
                )
            )
        ).all()
    )
    candidate_ids = set(author_scores) | set(owners.values())
    snapshots = {}
    candidate_list = sorted(candidate_ids - hidden)
    for offset in range(0, len(candidate_list), 100):
        snapshots.update(
            await get_user_snapshot_batch(
                db, user_ids=candidate_list[offset : offset + 100]
            )
        )
    # 无发帖历史的活跃账号也能成为候选，而不是永远无法进入发现页。
    users = await chat_identity.search_users(db, None, limit=50)
    extra_ids = [
        uuid.UUID(str(u["user_id"]))
        for u in users
        if uuid.UUID(str(u["user_id"])) not in hidden
    ]
    snapshots.update(await get_user_snapshot_batch(db, user_ids=extra_ids))

    def recommendation(
        kind: str, identity: str, label: str, score: float, data: Any
    ) -> dict[str, Any] | None:
        signal = signal_map.get((kind, identity))
        if signal and signal.uninterested:
            return None
        score = math.log1p(max(score, 0)) + (signal.score if signal else 0)
        if not math.isfinite(score) or score < 0:
            return None
        return {
            "kind": {"publisher": 0, "account": 1, "realm": 2}[kind],
            "reference_id": identity,
            "label": label,
            "score": round(score, 4),
            "reasons": [
                "interest"
                if signal
                else ("recent_activity" if score > 0 else "public_profile")
            ],
            "data": data,
        }

    pubs, accounts, realms = [], [], []
    for p in organizations:
        owner = owners.get(p.id)
        if p.id in subscribed or owner in hidden:
            continue
        item = recommendation(
            "publisher",
            str(p.id),
            p.nick or p.name,
            publisher_scores.get(p.id, 0),
            _publisher_dict(p, snapshots.get(owner), base_url),
        )
        if item:
            pubs.append(item)
    for uid, snap in snapshots.items():
        if uid in hidden or uid in followed:
            continue
        item = recommendation(
            "account",
            str(uid),
            snap.nickname or snap.username,
            author_scores.get(uid, 0),
            _account_dict(snap, uid, timestamp=now_iso(), base_url=base_url),
        )
        if item:
            accounts.append(item)
    followed_boards = set(await interaction.get_followed_board_ids(db, account_id))
    for board in await content.discovery_boards(db):
        if uuid.UUID(board["id"]) in followed_boards:
            continue
        item = recommendation(
            "realm", board["id"], board["title"], board.pop("activity"), board
        )
        if item:
            realms.append(item)
    return {
        key: sorted(items, key=lambda i: (-i["score"], i["reference_id"]))[:20]
        for key, items in [
            ("suggested_publishers", pubs),
            ("suggested_accounts", accounts),
            ("suggested_realms", realms),
        ]
    }
