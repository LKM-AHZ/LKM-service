"""notification 订阅任务：消费既有业务行为事件生成站内信（M6.8）。

订阅 ``notification`` 与 points 三订阅**同 topic**（``biz/points.apply``）但订阅名不同，
故各收全量事件、各记各的幂等账（``worker._dispatch_with_dedup`` 的 scope = 订阅名）。

只处理「针对某内容/某评论」且目标可解析的事件：
- ``like`` + ``item:{id}``      → 通知内容作者 ``content_liked``
- ``comment`` + ``comment:{id}`` → 通知内容作者 ``content_commented``；
  若是回复（``parent_id`` 非空）另通知父评论作者 ``comment_replied``

不产通知的事件：``post``/``competition``/``file_approved``/``article:like`` 等是
「自己触发自己」或目标实体不在统一内容表；``answer_accepted`` 用于计数，
``qa_accept_notice`` 以提问者为主体定向通知回答者。

落库与推送的关系：**以库为准**——先入库并提交，再 best-effort 推送（Redis/WS 失败不影响
通知存在）；偏好关闭只静音实时推送，库里的站内信照落（用户刷新仍可见）。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, NamedTuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.bus.topics import (
    SUB_NOTIFICATION,
    SUB_NOTIFY,
)
from app.config import settings
from app.db.session import new_worker_session as new_session
from app.modules.notification.huawei import push_to_user
from app.modules.notification.service import (
    NotificationType,
    create_notification,
    is_type_enabled,
)
from app.ports import comment as comment_port
from app.ports import content as content_port
from app.ports import interaction as interaction_port
from app.ports import qa as qa_port
from app.ports.snapshot import get_user_snapshot
from app.task_registry import register_task
from app.ws.broker import publish_notification

logger = logging.getLogger(__name__)


class _Target(NamedTuple):
    """一条待生成通知的目标：收件人 + 类型 + 聚合目标 + 展示字段。"""

    owner_id: uuid.UUID
    kind: str
    target_id: uuid.UUID
    payload: dict[str, Any]


def _split_ref(ref_id: str) -> tuple[str, uuid.UUID] | None:
    """解析 ``{prefix}:{id}`` 形式的 ref_id；格式不符返回 None。"""
    prefix, sep, raw = ref_id.partition(":")
    if not sep:
        return None
    try:
        return prefix, uuid.UUID(raw)
    except ValueError:
        return None


async def _watch_targets(
    db: AsyncSession,
    item: Any,
    payload: dict[str, Any],
    *,
    exclude: set[uuid.UUID],
) -> list[_Target]:
    """单帖 watch 的收件人（``notify_level='none'`` 已在读口排除）。"""
    user_ids = await interaction_port.list_watch_user_ids(db, item.id)
    return [
        _Target(
            owner_id=uid,
            kind=NotificationType.POST_WATCH_ACTIVITY,
            target_id=item.id,
            payload=dict(payload),
        )
        for uid in user_ids
        if uid not in exclude
    ]


async def _resolve_targets(db: AsyncSession, event: str, ref_id: str) -> list[_Target]:
    """把行为事件解析为通知目标列表（无法解析/无作者 → 空列表，静默跳过）。"""
    parsed = _split_ref(ref_id)
    if parsed is None:
        return []
    prefix, ref = parsed

    if event == "post" and prefix == "item":
        # 新帖 fanout：命中 board / column / tag 订阅的用户（草稿与待审不通知）
        item = await content_port.item_brief(db, ref)
        if item is None or item.author_id is None or item.status != "published":
            return []
        targets: list[tuple[str, str]] = [("board", str(item.board_id))]
        if item.column_id is not None:
            targets.append(("column", str(item.column_id)))
        targets.extend(("tag", tag) for tag in item.tags)
        recipients = await interaction_port.list_subscription_user_ids(db, targets)
        payload = {
            "title": item.title,
            "url": f"/content/posts/{item.id}",
        }
        return [
            _Target(
                owner_id=uid,
                kind=NotificationType.SUBSCRIPTION_NEW_POST,
                target_id=item.id,
                payload=dict(payload),
            )
            for uid in recipients
        ]

    if event == "like" and prefix == "item":
        item = await content_port.item_brief(db, ref)
        if item is None:
            return []
        base: dict[str, Any] = {
            "title": item.title,
            "url": f"/content/posts/{item.id}",
        }
        excluded: set[uuid.UUID] = set()
        targets = []
        if item.author_id is not None:
            targets.append(
                _Target(
                    owner_id=item.author_id,
                    kind=NotificationType.CONTENT_LIKED,
                    target_id=item.id,
                    payload=dict(base),
                )
            )
            excluded.add(item.author_id)
        targets.extend(
            await _watch_targets(db, item, base, exclude=excluded)
        )
        return targets

    if event == "comment" and prefix == "comment":
        comment = await comment_port.comment_brief(db, ref)
        if comment is None:
            return []
        item = await content_port.item_brief(db, comment.content_id)
        if item is None:
            return []
        base: dict[str, Any] = {
            "title": item.title,
            "url": f"/content/posts/{item.id}",
            "comment_id": str(comment.id),
        }
        targets: list[_Target] = []
        excluded: set[uuid.UUID] = set()
        if item.author_id is not None:
            targets.append(
                _Target(
                    owner_id=item.author_id,
                    kind=NotificationType.CONTENT_COMMENTED,
                    target_id=item.id,
                    payload=dict(base),
                )
            )
            excluded.add(item.author_id)
        if comment.parent_id is not None:
            parent = await comment_port.comment_brief(db, comment.parent_id)
            if parent is not None:
                targets.append(
                    _Target(
                        owner_id=parent.user_id,
                        kind=NotificationType.COMMENT_REPLIED,
                        target_id=item.id,
                        payload=dict(base),
                    )
                )
                excluded.add(parent.user_id)
        targets.extend(
            await _watch_targets(db, item, base, exclude=excluded)
        )
        return targets

    if event == "qa_accept_notice" and prefix == "answer":
        answer = await qa_port.qa_answer_brief(db, ref)
        if answer is None:
            return []
        question = await qa_port.qa_question_brief(db, answer.question_id)
        if question is None:
            return []
        return [
            _Target(
                owner_id=answer.author_id,
                kind=NotificationType.QA_ANSWER_ACCEPTED,
                target_id=question.id,
                payload={
                    "title": question.title,
                    "url": f"/qa/{question.id}",
                    "points": question.bounty_per_person,
                },
            )
        ]

    return []


async def _actor_name(db: AsyncSession, actor_id: uuid.UUID) -> str:
    """触发者展示名（展示增强项：任何失败都降级为空串，不能让通知丢失）。

    snapshot 读缝自身对「AUTH 不可达」是 fail-open 的，但若 seam 关闭且业务库无
    ``users`` 表（拆库后的真实部署）会抛 ``UndefinedTable``——此处兜住并回滚，使
    当前事务恢复可用（调用点在所有写入之前，回滚无副作用）。
    """
    try:
        snap = await get_user_snapshot(db, user_id=actor_id)
    except Exception:
        logger.warning("actor name lookup failed uid=%s; 降级为空名", actor_id)
        await db.rollback()
        return ""
    return snap.display_name if snap is not None else ""


async def notify_from_point_event(
    actor_id: uuid.UUID | str, event: str, ref_id: str
) -> None:
    """订阅 handler：解析事件 → 落站内信 → 提交后推送（best-effort）。"""
    actor_id = uuid.UUID(str(actor_id))
    db = await new_session()
    pending: list[tuple[uuid.UUID, uuid.UUID, str, dict[str, Any], bool]] = []
    try:
        targets = [
            t
            for t in await _resolve_targets(db, event, ref_id)
            if t.owner_id != actor_id
        ]
        if targets:
            actor_name = await _actor_name(db, actor_id)
            for t in targets:
                enabled = await is_type_enabled(db, t.owner_id, t.kind)
                row = await create_notification(
                    db,
                    user_id=t.owner_id,
                    type=t.kind,
                    actor_id=actor_id,
                    target_id=t.target_id,
                    payload={
                        **t.payload,
                        "actor_id": str(actor_id),
                        "actor_name": actor_name,
                    },
                    aggregate_window_s=settings.notification_aggregate_window_s,
                )
                if row is None:
                    # 收件人与 actor 之间存在 block/mute：通知被抑制，不落库也不推送
                    continue
                pending.append(
                    (row.user_id, row.id, row.type, dict(row.payload), enabled)
                )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()

    for user_id, nid, type_, payload, enabled in pending:
        if not enabled:
            continue
        count = int(payload.get("count", 1) or 1)
        event_id = (
            f"notification:{nid}" if count <= 1 else f"notification:{nid}:{count}"
        )
        await publish_notification(
            user_id,
            {
                "event": "notification_created",
                "notification_id": str(nid),
                "type": type_,
                "payload": payload,
            },
            event_id=event_id,
            version=nid.int,
        )
        await push_to_user(user_id, payload)


register_task(SUB_NOTIFICATION.name, "apply_point_event", notify_from_point_event)


async def deliver_notification(notification_id: str) -> None:
    """投递已提交的站内信，重试使用稳定 event_id。"""
    from app.modules.notification.models import Notification

    db = await new_session()
    try:
        row = await db.get(Notification, uuid.UUID(notification_id))
        if row is None or not await is_type_enabled(db, row.user_id, row.type):
            return
        user_id, nid, kind, payload = row.user_id, row.id, row.type, dict(row.payload)
    finally:
        await db.close()
    count = int(payload.get("count", 1) or 1)
    await publish_notification(
        user_id,
        {
            "event": "notification_created",
            "notification_id": str(nid),
            "type": kind,
            "payload": payload,
        },
        event_id=f"notification:{nid}:{count}",
        version=nid.int,
    )
    await push_to_user(user_id, payload)


register_task(SUB_NOTIFY.name, "deliver_notification", deliver_notification)
