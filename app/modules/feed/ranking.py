"""Heat ranking over all visible sources in the configured window, with stable paging."""

import datetime
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.modules.feed import feed
from app.modules.feed.models import FeedRankingSnapshot
from app.modules.feed.schemas import FeedItem, FeedResponse
from app.ports import feed as feed_port
from app.ports import moderation


async def hot_timeline(
    db: AsyncSession,
    user_id: uuid.UUID | None,
    cursor: str | None,
    limit: int,
    hidden: set[uuid.UUID],
) -> FeedResponse:
    from app.modules.feed.service import _compute_scores, _fill_authors, _filter_hidden

    index = 0
    if cursor:
        try:
            prefix, key, raw_index = cursor.split(":")
            if prefix != "hot":
                raise ValueError()
            index = int(raw_index)
            snapshot = await db.get(FeedRankingSnapshot, uuid.UUID(key))
            if (
                snapshot is None
                or snapshot.viewer_id != user_id
                or snapshot.expires_at <= now_iso()
                or index < 0
            ):
                raise ValueError()
        except (ValueError, TypeError):
            raise BizError(
                CommonErr.INVALID_INPUT, "热门流游标无效或已过期，请刷新"
            ) from None
    else:
        now = now_iso()
        cutoff = now - datetime.timedelta(days=settings.feed_hot_window_days)
        candidates = []
        for source in feed.HOT_SOURCES:
            stamp, uid = None, None
            while True:
                batch = await feed.SOURCES[source](db, None, None, stamp, uid, 500)
                recent = [
                    i for i in batch if i.created_at >= cutoff and i.created_at <= now
                ]
                candidates.extend(recent)
                if len(batch) < 500 or not recent:
                    break
                stamp, uid = batch[-1].created_at, batch[-1].id
        rules = await moderation.load_active_rules(db)
        candidates, mods = _filter_hidden(
            [i for i in candidates if i.author_id not in hidden], rules
        )
        await _compute_scores(candidates, None, mods)
        candidates.sort(
            key=lambda i: (i.sort_score, i.created_at, i.id, i.item_type), reverse=True
        )
        await _fill_authors(db, candidates)
        snapshot = FeedRankingSnapshot(
            viewer_id=user_id,
            items=[i.model_dump(mode="json") for i in candidates],
            expires_at=now + datetime.timedelta(minutes=15),
        )
        db.add(snapshot)
        await db.flush()
    # Recheck moderation and block/mute on every page; a snapshot cannot bypass a new hide.
    rules = await moderation.load_active_rules(db)
    source_ids: dict[str, list[uuid.UUID]] = {}
    for raw in snapshot.items[index:]:
        source_ids.setdefault(raw["item_type"], []).append(uuid.UUID(raw["id"]))
    visible_ids = await feed_port.visible_source_ids(db, source_ids)
    page = []
    while index < len(snapshot.items) and len(page) < limit:
        item = FeedItem.model_validate(snapshot.items[index])
        index += 1
        if (
            (item.item_type, item.id) not in visible_ids
            or item.author_id in hidden
            or moderation.evaluate(
                f"{item.title} {item.content_preview}", rules
            ).should_hide
        ):
            continue
        page.append(item)
    return FeedResponse(
        items=page,
        next_cursor=f"hot:{snapshot.id}:{index}"
        if index < len(snapshot.items)
        else None,
    )
