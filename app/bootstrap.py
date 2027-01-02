"""app 侧自注册：把业务模块的模型/任务、错误码、seed 步骤与自有端口实现登记进 core。

装配根 ``boot.assemble`` 调用 :func:`register`。core 因而不知道任何业务模块名，
app 也不需要 import auth。

模型与任务清单来自 :mod:`app.modules.spec`
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.spec import APP_MODEL_MODULES, APP_TASK_MODULES

_registered = False


class _DeveloperMetadataImpl:
    async def resolve(
        self,
        db: AsyncSession,
        *,
        actor_id: uuid.UUID | None,
        project_id: uuid.UUID | None,
        publisher_id: uuid.UUID | None,
        picture_id: uuid.UUID | None,
        background_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        from app.err import BizError, CommonErr
        from app.modules import organizations, projects
        from app.modules.files.read_api import public_app_files

        project, developer = None, None
        if publisher_id:
            if actor_id is None:
                raise BizError(CommonErr.FORBIDDEN)
            pub = await organizations.developer_organization(db, publisher_id, actor_id)
            developer = dict(
                id=str(actor_id), publisher_id=str(publisher_id), publisher=pub
            )
        if project_id:
            if actor_id is None or developer is None:
                raise BizError(
                    CommonErr.INVALID_INPUT, "project requires a developer publisher"
                )
            project = await projects.developer_project(db, project_id, actor_id)
            project.update(developer=developer, developer_id=str(actor_id))
        refs = await public_app_files(db, [i for i in [picture_id, background_id] if i])
        return dict(
            project=project,
            developer=developer,
            picture=refs.get(str(picture_id)),
            background=refs.get(str(background_id)),
        )


class _ContentStatsImpl:
    """``core.ports.content_stats`` 的业务侧实现（core 不得知道业务表）。"""

    async def count_content_created_by_day(self, days: int) -> dict[str, int]:
        from app.modules.content.daily_stats import count_content_created_by_day

        return await count_content_created_by_day(days)


class _AccountReaderImpl:
    async def account_profiles(self, db: Any, ids: Any, base_url: str) -> Any:
        from app.modules.accounts.read_api import account_profiles

        return await account_profiles(db, ids, base_url)

    async def hydrate_accounts(self, db: Any, value: Any, base_url: str) -> Any:
        from app.modules.accounts.read_api import hydrate_accounts

        return await hydrate_accounts(db, value, base_url)

    async def current_statuses(self, db: Any, ids: Any) -> Any:
        from app.modules.accounts.presence import current_statuses

        return await current_statuses(db, ids)


class _ContributionReaderImpl:
    async def counts(self, db: AsyncSession, uid: uuid.UUID) -> dict[str, int]:
        from sqlalchemy import func, select

        from app.modules.content.models import ContentItem
        from app.modules.posts.models import Post, PostFeatured
        from app.modules.projects.models import Project
        from app.ports import chat_identity

        rows = await chat_identity.profiles_by_user_ids(db, [uid])
        legacy_featured = int(
            await db.scalar(
                select(func.count())
                .select_from(ContentItem)
                .where(
                    ContentItem.author_id == uid,
                    ContentItem.is_featured.is_(True),
                    ContentItem.status == "published",
                    ContentItem.deleted_at.is_(None),
                )
            )
            or 0
        )
        return {
            "onboarding": int(bool(rows and rows[0].get("onboarding_completed"))),
            "featured_count": legacy_featured
            + int(
                await db.scalar(
                    select(func.count())
                    .select_from(PostFeatured)
                    .join(Post, Post.id == PostFeatured.post_id)
                    .where(Post.account_id == uid, Post.deleted_at.is_(None))
                )
                or 0
            ),
            "project_count": int(
                await db.scalar(
                    select(func.count())
                    .select_from(Project)
                    .where(Project.applicant_id == uid, Project.status == "active")
                )
                or 0
            ),
            "column_articles": int(
                await db.scalar(
                    select(func.count())
                    .select_from(ContentItem)
                    .where(
                        ContentItem.author_id == uid,
                        ContentItem.content_type == "column_post",
                        ContentItem.status == "published",
                        ContentItem.deleted_at.is_(None),
                    )
                )
                or 0
            ),
        }


class _PointsWriterImpl:
    """``core.ports.points`` 的业务侧实现：原样转发，保住同事务与幂等语义。"""

    async def enqueue_event(
        self, db: AsyncSession, user_id: uuid.UUID, event: str, ref_id: str
    ) -> None:
        from app.modules.points.rules import enqueue_points_event

        await enqueue_points_event(db, user_id, event, ref_id)

    async def reward(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        delta: int,
        reason: str,
        ref_type: str,
        ref_id: str,
        *,
        allow_negative: bool = False,
    ) -> Any:
        from app.modules.points.service import reward

        return await reward(
            db,
            user_id,
            delta,
            reason,
            ref_type,
            ref_id,
            allow_negative=allow_negative,
        )

    async def spend(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        amount: int,
        reason: str,
        ref_type: str,
        ref_id: str,
    ) -> Any:
        from app.modules.points.service import spend

        return await spend(db, user_id, amount, reason, ref_type, ref_id)


class _PointsReaderImpl:
    async def awarded_scores(
        self, db: AsyncSession, ids: list[uuid.UUID]
    ) -> dict[str, int]:
        from sqlalchemy import func, select

        from app.modules.points.models import PointsLedger

        return {
            str(ref): int(total)
            for ref, total in (
                await db.execute(
                    select(PointsLedger.ref_id, func.sum(PointsLedger.delta))
                    .where(
                        PointsLedger.ref_type == "post_featured",
                        PointsLedger.ref_id.in_([str(i) for i in ids]),
                    )
                    .group_by(PointsLedger.ref_id)
                )
            ).all()
        }

    async def experience_batch(
        self, db: AsyncSession, ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, tuple[int, int, float]]:
        from sqlalchemy import func, select

        from app.modules.points.models import PointsLedger
        from app.modules.points.service import level_for_balance

        sums = dict(
            (
                await db.execute(
                    select(PointsLedger.user_id, func.sum(PointsLedger.delta))
                    .where(PointsLedger.user_id.in_(ids), PointsLedger.delta > 0)
                    .group_by(PointsLedger.user_id)
                )
            ).all()
        )
        result = {}
        for uid in ids:
            exp = int(sums.get(uid, 0))
            level, _, progress = level_for_balance(exp)
            result[uid] = (exp, level, min(progress, 99) / 100.0)
        return result

    async def checkin_history(
        self, db: AsyncSession, user_id: uuid.UUID, *, year: int, month: int
    ) -> list[Any]:
        from app.modules.points.service import list_checkin_history

        return await list_checkin_history(db, user_id, year=year, month=month)

    """``core.ports.points`` 读面实现：成长体系（累计经验/等级/正流水）。"""

    async def experience_progress(
        self, db: AsyncSession, *, user_id: uuid.UUID
    ) -> tuple[int, int, float]:
        from app.modules.points.service import experience_progress

        return await experience_progress(db, user_id)

    async def earned_ledger_page(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        offset: int,
        limit: int,
    ) -> tuple[list[dict[str, Any]], int]:
        from app.modules.points.service import list_experience

        rows, total = await list_experience(db, user_id, offset=offset, limit=limit)
        return (
            [
                {
                    "id": str(row.id),
                    "delta": row.delta,
                    "reason": row.reason,
                    "ref_type": row.ref_type,
                    "created_at": row.created_at,
                }
                for row in rows
            ],
            total,
        )


class _ReportsWriterImpl:
    """``core.ports.reports`` 的实现：转发到 admin 域的写入口径。"""

    async def create_if_absent(
        self,
        db: AsyncSession,
        *,
        type: str,
        target_id: str,
        target_title: str,
        reporter_id: uuid.UUID | None,
        reporter_name: str,
        reason: str,
        created_at: str | None = None,
    ) -> bool:
        from app.modules.admin.reports_writer import create_if_absent

        return await create_if_absent(
            db,
            type=type,
            target_id=target_id,
            target_title=target_title,
            reporter_id=reporter_id,
            reporter_name=reporter_name,
            reason=reason,
            created_at=created_at,
        )


class _NotificationWriterImpl:
    """Notification writes and opaque push-device dispatch."""

    async def list_push_devices(self, db: Any, user_id: uuid.UUID) -> Any:
        from app.modules.notification.push_service import list_push_devices

        return await list_push_devices(db, user_id)

    async def list_push_devices_for_users(self, db: Any, user_ids: Any) -> Any:
        from app.modules.notification.push_service import list_push_devices_for_users

        return await list_push_devices_for_users(db, user_ids)

    async def send_chat_push_many(
        self, db: Any, devices: Any, payload: dict[str, Any]
    ) -> Any:
        from app.modules.notification.push_service import send_chat_push_many

        return await send_chat_push_many(db, devices, payload)

    async def create_and_dispatch(self, db: AsyncSession, **kwargs: Any) -> Any:
        from app.modules.notification.service import create_and_dispatch

        return await create_and_dispatch(db, **kwargs)

    def type_value(self, name: str) -> str:
        from app.modules.notification.service import NotificationType

        return NotificationType[name].value

    async def create(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        type: str,
        payload: dict[str, Any] | None = None,
        actor_id: uuid.UUID | None = None,
        target_id: uuid.UUID | None = None,
    ) -> Any:
        from app.modules.notification.service import create_notification

        return await create_notification(
            db,
            user_id=user_id,
            type=type,
            payload=payload,
            actor_id=actor_id,
            target_id=target_id,
        )


class _ModerationEngineImpl:
    """``core.ports.moderation`` 的实现：转发到 admin 域的规则引擎。"""

    async def load_active_rules(self, db: AsyncSession) -> list[Any]:
        from app.modules.admin.moderation.engine import load_active_rules

        return await load_active_rules(db)

    def evaluate(self, text: str, rules: list[Any]) -> Any:
        from app.modules.admin.moderation.engine import evaluate

        return evaluate(text, rules)


class _ProjectsReadImpl:
    """``core.ports.projects`` 的实现：转发到 projects 域的只读 API。"""

    def search_select(self, term: str) -> Any:
        from app.modules.projects.search_api import search_select

        return search_select(term)

    async def search_count(self, db: AsyncSession, term: str) -> int:
        from app.modules.projects.search_api import count_matching

        return await count_matching(db, term)

    def select_rows_by_ids(self, ids: list[uuid.UUID]) -> Any:
        from app.modules.projects.search_api import select_rows_by_ids

        return select_rows_by_ids(ids)

    async def list_uploadable_projects(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> list[dict[str, str]]:
        from app.modules.projects.read_api import list_uploadable_projects

        return await list_uploadable_projects(db, user_id)

    async def count_for_user(self, db: AsyncSession, user_id: uuid.UUID) -> int:
        from app.modules.projects.read_api import count_for_user

        return await count_for_user(db, user_id)

    def member_exists_clause(self, user_id: uuid.UUID, *, outer_column: Any) -> Any:
        from app.modules.projects.read_api import member_exists_clause

        return member_exists_clause(user_id, outer_column=outer_column)

    async def can_upload_to_project(
        self, db: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID
    ) -> bool:
        from app.modules.projects.read_api import can_upload_to_project

        return await can_upload_to_project(db, project_id, user_id)

    async def is_member(
        self, db: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID
    ) -> bool:
        from app.modules.projects.read_api import is_member

        return await is_member(db, project_id, user_id)

    async def pending_project_applications(self, db: AsyncSession) -> tuple[int, Any]:
        from app.modules.projects.read_api import pending_project_applications

        return await pending_project_applications(db)

    def select_feed_source(self, **kwargs: Any) -> Any:
        from app.modules.projects.feed_api import select_source

        return select_source(**kwargs)


class _ExamReadImpl:
    """``core.ports.exam`` 的实现：转发到 exam 域的只读判定。"""

    async def has_normal_certification(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> bool:
        from app.modules.exam.read_api import has_normal_certification

        return await has_normal_certification(db, user_id)


class _ContentAdminImpl:
    """``core.ports.content_admin`` 的实现：转发到 content 域的后台操作。"""

    async def list_items(
        self, db: AsyncSession, *, page: int, limit: int, content_type: str | None
    ) -> Any:
        from app.modules.content.admin_api import list_items

        return await list_items(db, page=page, limit=limit, content_type=content_type)

    async def delete_item(
        self,
        db: AsyncSession,
        item_id: uuid.UUID,
        actor_id: uuid.UUID,
        *,
        as_admin: bool = True,
    ) -> uuid.UUID:
        from app.modules.content.admin_api import delete_item

        return await delete_item(db, item_id, actor_id, as_admin=as_admin)

    async def delete_series(
        self,
        db: AsyncSession,
        series_id: uuid.UUID,
        actor_id: uuid.UUID,
        *,
        as_admin: bool = True,
    ) -> uuid.UUID:
        from app.modules.content.admin_api import delete_series

        return await delete_series(db, series_id, actor_id, as_admin=as_admin)

    async def delete_blog_comment(
        self,
        db: AsyncSession,
        series_id: uuid.UUID,
        comment_id: uuid.UUID,
        actor_id: uuid.UUID,
        *,
        as_admin: bool = True,
    ) -> uuid.UUID:
        from app.modules.content.admin_api import delete_blog_comment

        return await delete_blog_comment(
            db, series_id, comment_id, actor_id, as_admin=as_admin
        )

    async def delete_article_comment(
        self,
        db: AsyncSession,
        comment_id: uuid.UUID,
        actor_id: uuid.UUID,
        *,
        as_admin: bool = True,
    ) -> uuid.UUID:
        from app.modules.content.admin_api import delete_article_comment

        return await delete_article_comment(db, comment_id, actor_id, as_admin=as_admin)


class _AdminGuardImpl:
    """``core.ports.admin_guard`` 的实现：绑定后台 2FA 依赖对象。"""

    def __init__(self) -> None:
        from app.modules.admin.deps import require_admin_2fa

        self.require_admin_2fa = require_admin_2fa


class _FeedFanoutImpl:
    async def visible_source_ids(
        self, db: AsyncSession, source_ids: dict[str, list[uuid.UUID]]
    ) -> set[tuple[str, uuid.UUID]]:
        from app.modules.columns.feed_api import select_source as column_source
        from app.modules.content.feed_api import select_source as content_source
        from app.modules.projects.feed_api import select_source as project_source
        from app.modules.qa.feed_api import select_source as qa_source

        visible = set()
        for kind, ids in source_ids.items():
            params: dict[str, Any] = dict(
                author_ids=None,
                board_ids=None,
                before_time=None,
                before_id=None,
                after_time=None,
                after_id=None,
                limit=len(ids),
            )
            if kind in {"discussion", "article", "blog"}:
                stmt = content_source(kind, **params)
            elif kind == "column":
                stmt = column_source(**params)
            elif kind == "qa":
                stmt = qa_source(**params)
            elif kind == "project":
                stmt = project_source(**params)
            else:
                continue
            model = stmt.column_descriptions[0]["entity"]
            rows = (await db.scalars(stmt.where(model.id.in_(ids)))).all()
            visible.update((kind, r.id) for r in rows)
        return visible

    """``core.ports.feed`` 的实现：转发到 feed 域的物化写入口。"""

    async def backfill_author(
        self, db: AsyncSession, follower_id: uuid.UUID, author_id: uuid.UUID, limit: int
    ) -> int:
        from app.modules.feed.fanout import backfill_author

        return await backfill_author(db, follower_id, author_id, limit)

    async def backfill_board(
        self, db: AsyncSession, follower_id: uuid.UUID, board_id: uuid.UUID, limit: int
    ) -> int:
        from app.modules.feed.fanout import backfill_board

        return await backfill_board(db, follower_id, board_id, limit)

    async def remove_author_items(
        self,
        db: AsyncSession,
        follower_id: uuid.UUID,
        author_id: uuid.UUID,
        keep_boards: set[uuid.UUID],
    ) -> int:
        from app.modules.feed.fanout import remove_author_items

        return await remove_author_items(db, follower_id, author_id, keep_boards)

    async def remove_board_items(
        self,
        db: AsyncSession,
        follower_id: uuid.UUID,
        board_id: uuid.UUID,
        keep_authors: set[uuid.UUID],
    ) -> int:
        from app.modules.feed.fanout import remove_board_items

        return await remove_board_items(db, follower_id, board_id, keep_authors)

    async def remove_source_item(self, db: AsyncSession, source_id: uuid.UUID) -> int:
        from app.modules.feed.fanout import remove_source_item

        return await remove_source_item(db, source_id)


class _InteractionReadImpl:
    """``core.ports.interaction`` 的实现：转发到 interaction 域的读口。"""

    async def get_following_ids(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> list[uuid.UUID]:
        from app.modules.interaction.service import get_following_ids

        return await get_following_ids(db, user_id)

    async def get_followed_board_ids(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> list[uuid.UUID]:
        from app.modules.interaction.service import get_followed_board_ids

        return await get_followed_board_ids(db, user_id)

    async def list_bigv_author_ids(
        self, db: AsyncSession, *, threshold: int
    ) -> list[uuid.UUID]:
        from app.modules.interaction.service import list_bigv_author_ids

        return await list_bigv_author_ids(db, threshold=threshold)

    async def list_follower_ids(
        self, db: AsyncSession, author_id: uuid.UUID, *, limit: int
    ) -> list[uuid.UUID]:
        from app.modules.interaction.service import list_follower_ids

        return await list_follower_ids(db, author_id, limit=limit)

    async def list_board_follower_ids(
        self, db: AsyncSession, board_id: uuid.UUID, *, limit: int
    ) -> list[uuid.UUID]:
        from app.modules.interaction.service import list_board_follower_ids

        return await list_board_follower_ids(db, board_id, limit=limit)

    async def list_friends(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> list[uuid.UUID]:
        from app.modules.interaction.friends_service import list_friends

        return await list_friends(db, user_id)

    async def get_blocked_ids(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> list[uuid.UUID]:
        from app.modules.interaction.read_api import get_blocked_ids

        return await get_blocked_ids(db, user_id)

    async def get_muted_ids(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> list[uuid.UUID]:
        from app.modules.interaction.read_api import get_muted_ids

        return await get_muted_ids(db, user_id)

    async def get_hidden_author_ids(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> list[uuid.UUID]:
        from app.modules.interaction.read_api import get_hidden_author_ids

        return await get_hidden_author_ids(db, user_id)

    async def is_blocked_either_direction(
        self, db: AsyncSession, user_id: uuid.UUID, other_id: uuid.UUID
    ) -> bool:
        from app.modules.interaction.read_api import is_blocked_either_direction

        return await is_blocked_either_direction(db, user_id, other_id)

    async def is_muted(
        self, db: AsyncSession, user_id: uuid.UUID, target_id: uuid.UUID
    ) -> bool:
        from app.modules.interaction.read_api import is_muted

        return await is_muted(db, user_id, target_id)

    async def list_ids_hiding_actor(
        self, db: AsyncSession, *, actor_id: uuid.UUID, candidate_ids: Any
    ) -> Any:
        from app.modules.interaction.read_api import list_ids_hiding_actor

        return await list_ids_hiding_actor(
            db, actor_id=actor_id, candidate_ids=candidate_ids
        )

    async def list_subscription_user_ids(
        self, db: AsyncSession, targets: list[tuple[str, str]]
    ) -> list[uuid.UUID]:
        from app.modules.interaction.read_api import list_subscription_user_ids

        return await list_subscription_user_ids(db, targets)

    async def list_watch_user_ids(
        self, db: AsyncSession, content_id: uuid.UUID
    ) -> list[uuid.UUID]:
        from app.modules.interaction.read_api import list_watch_user_ids

        return await list_watch_user_ids(db, content_id)

    async def watch_post(
        self, db: AsyncSession, user_id: uuid.UUID, content_id: uuid.UUID
    ) -> None:
        from app.modules.interaction.read_api import watch_post

        await watch_post(db, user_id, content_id)

    def favorite_count_subquery(self, outer_column: Any) -> Any:
        from app.modules.interaction.read_api import favorite_count_subquery

        return favorite_count_subquery(outer_column)


class _ContentReadImpl:
    async def discovery_boards(self, db: AsyncSession) -> list[dict[str, Any]]:
        from app.modules.content.read_api import discovery_boards

        return await discovery_boards(db)

    def board_search_select(self, term: str) -> Any:
        from app.modules.content.search_api import board_search_select

        return board_search_select(term)

    async def board_search_count(self, db: AsyncSession, term: str) -> int:
        from app.modules.content.search_api import board_search_count

        return await board_search_count(db, term)

    def select_board_rows_by_ids(self, ids: list[uuid.UUID]) -> Any:
        from app.modules.content.search_api import select_board_rows_by_ids

        return select_board_rows_by_ids(ids)

    """``core.ports.content`` 的实现：转发到 content 域的只读摘要。"""

    async def item_brief(self, db: AsyncSession, item_id: uuid.UUID) -> Any:
        from app.modules.content.read_api import item_brief

        return await item_brief(db, item_id)

    async def list_liked_items(
        self, db: AsyncSession, user_id: uuid.UUID, *, offset: int, limit: int
    ) -> tuple[list[dict[str, Any]], int]:
        from app.modules.content.read_api import list_liked_items

        return await list_liked_items(db, user_id, offset=offset, limit=limit)

    async def get_item_info(self, db: AsyncSession, item_id: uuid.UUID) -> Any:
        from app.modules.content.read_api import get_item_info

        return await get_item_info(db, item_id)

    async def author_totals(
        self, db: AsyncSession, author_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, tuple[int, int]]:
        from app.modules.content.read_api import author_totals

        return await author_totals(db, author_ids)

    async def author_reaction_totals(
        self, db: AsyncSession, author_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, tuple[int, int]]:
        from app.modules.content.read_api import author_reaction_totals

        return await author_reaction_totals(db, author_ids)

    async def daily_published_counts(
        self,
        db: AsyncSession,
        author_ids: list[uuid.UUID],
        *,
        start: Any,
        end: Any,
    ) -> dict[Any, int]:
        from app.modules.content.read_api import daily_published_counts

        return await daily_published_counts(db, author_ids, start=start, end=end)

    async def find_board_id(self, db: AsyncSession, slug: str) -> uuid.UUID | None:
        from app.modules.content.read_api import find_board_id

        return await find_board_id(db, slug)

    async def visible_board_exists(self, db: AsyncSession, board_id: uuid.UUID) -> bool:
        from app.modules.content.read_api import visible_board_exists

        return await visible_board_exists(db, board_id)

    def visible_board_ids_select(self) -> Any:
        from app.modules.content.read_api import visible_board_ids_select

        return visible_board_ids_select()

    async def count_discussions(self, db: AsyncSession) -> int:
        from app.modules.content.read_api import count_discussions

        return await count_discussions(db)

    async def daily_discussion_counts(
        self, db: AsyncSession, start: Any, days: int
    ) -> dict[Any, int]:
        from app.modules.content.read_api import daily_discussion_counts

        return await daily_discussion_counts(db, start, days)

    async def pending_board_applications(self, db: AsyncSession) -> tuple[int, Any]:
        from app.modules.content.read_api import pending_board_applications

        return await pending_board_applications(db)

    def search_select(self, term: str, content_type: str | None) -> Any:
        from app.modules.content.search_api import search_select

        return search_select(term, content_type)

    async def search_count(
        self, db: AsyncSession, term: str, content_type: str | None
    ) -> int:
        from app.modules.content.search_api import count_matching

        return await count_matching(db, term=term, content_type=content_type)

    def select_matching(
        self, term: str, content_type: str | None, *, offset: int, limit: int
    ) -> Any:
        from app.modules.content.search_api import select_matching

        return select_matching(term, content_type, offset=offset, limit=limit)

    def select_published_by_ids(self, ids: list[uuid.UUID]) -> Any:
        from app.modules.content.search_api import select_published_by_ids

        return select_published_by_ids(ids)

    def tag_rows_select(
        self, tag: str, content_type: str | None, *, offset: int, limit: int
    ) -> Any:
        from app.modules.content.search_api import tag_rows_select

        return tag_rows_select(tag, content_type, offset=offset, limit=limit)

    async def tag_count(
        self, db: AsyncSession, tag: str, content_type: str | None = None
    ) -> int:
        from app.modules.content.search_api import tag_count

        return await tag_count(db, tag, content_type)

    async def search_type_counts(self, db: AsyncSession, term: str) -> dict[str, int]:
        from app.modules.content.search_api import search_type_counts

        return await search_type_counts(db, term)

    async def tag_cooccurrence_rows(
        self, db: AsyncSession, tag: str, *, limit: int
    ) -> list[str]:
        from app.modules.content.search_api import tag_cooccurrence_rows

        return await tag_cooccurrence_rows(db, tag, limit=limit)

    async def recent_tag_samples(self, db: AsyncSession, *, limit: int) -> list[str]:
        from app.modules.content.search_api import recent_tag_samples

        return await recent_tag_samples(db, limit=limit)

    def premium_rows_select(self, days: int | None, *, limit: int) -> Any:
        from app.modules.content.search_api import premium_rows_select

        return premium_rows_select(days, limit=limit)

    def recommend_rows_select(self, board_ids: list[uuid.UUID], *, limit: int) -> Any:
        from app.modules.content.search_api import recommend_rows_select

        return recommend_rows_select(board_ids, limit=limit)

    def active_authors_select(self, days: int, *, limit: int) -> Any:
        from app.modules.content.search_api import active_authors_select

        return active_authors_select(days, limit=limit)

    async def index_doc(self, db: AsyncSession, item_id: uuid.UUID) -> Any:
        from app.modules.content.search_api import index_doc

        return await index_doc(db, item_id)

    async def index_docs_batch(
        self, db: AsyncSession, *, after_id: uuid.UUID, limit: int
    ) -> Any:
        from app.modules.content.search_api import index_docs_batch

        return await index_docs_batch(db, after_id=after_id, limit=limit)

    def content_brief_view(self) -> Any:
        from app.modules.content.read_api import content_brief_view

        return content_brief_view()

    def board_brief_view(self) -> Any:
        from app.modules.content.read_api import board_brief_view

        return board_brief_view()

    async def bookmark_count(self, db: AsyncSession, content_id: uuid.UUID) -> Any:
        from app.modules.content.read_api import bookmark_count

        return await bookmark_count(db, content_id)

    async def bump_bookmark_count(
        self, db: AsyncSession, content_id: uuid.UUID, delta: int
    ) -> Any:
        from app.modules.content.read_api import bump_bookmark_count

        return await bump_bookmark_count(db, content_id, delta)

    async def exists_content(self, db: AsyncSession, content_id: uuid.UUID) -> bool:
        from app.modules.content.read_api import exists_content

        return await exists_content(db, content_id)

    async def item_counts(
        self, db: AsyncSession, content_id: uuid.UUID
    ) -> tuple[int, int] | None:
        from app.modules.content.read_api import item_counts

        return await item_counts(db, content_id)

    async def liked_by(
        self, db: AsyncSession, content_id: uuid.UUID, user_id: uuid.UUID
    ) -> bool:
        from app.modules.content.read_api import liked_by

        return await liked_by(db, content_id, user_id)

    async def list_column_posts(
        self,
        db: AsyncSession,
        column_id: uuid.UUID,
        *,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        from app.modules.content.read_api import list_column_posts

        return await list_column_posts(db, column_id, offset=offset, limit=limit)

    async def get_column_post(
        self,
        db: AsyncSession,
        post_id: uuid.UUID,
        column_id: uuid.UUID | None = None,
    ) -> dict[str, Any] | None:
        from app.modules.content.read_api import get_column_post

        return await get_column_post(db, post_id, column_id)

    def select_feed_source(self, kind: str, **kwargs: Any) -> Any:
        from app.modules.content.feed_api import select_source

        return select_source(kind, **kwargs)


class _ContentWriteImpl:
    """``core.ports.content`` 的写入侧实现（回答「提问同步为论坛条目」）。"""

    async def publish_qa_item(
        self,
        db: AsyncSession,
        *,
        author_id: uuid.UUID,
        question_id: uuid.UUID,
        title: str,
        content: str,
        excerpt: str,
        board_id: uuid.UUID | None = None,
    ) -> None:
        from app.modules.content.write_api import publish_qa_item

        await publish_qa_item(
            db,
            author_id=author_id,
            question_id=question_id,
            title=title,
            content=content,
            excerpt=excerpt,
            board_id=board_id,
        )

    async def create_column_post(
        self,
        db: AsyncSession,
        *,
        column_id: uuid.UUID,
        author_id: uuid.UUID,
        title: str,
        summary: str | None,
        content: str,
        cover_image: str | None = None,
    ) -> dict[str, Any]:
        from app.modules.content.write_api import create_column_post

        return await create_column_post(
            db,
            column_id=column_id,
            author_id=author_id,
            title=title,
            summary=summary,
            content=content,
            cover_image=cover_image,
        )

    async def ensure_board(self, db: AsyncSession, slug: str) -> uuid.UUID:
        from app.modules.content.write_api import ensure_board

        return await ensure_board(db, slug)

    async def publish_blog_item(
        self,
        db: AsyncSession,
        owner_id: uuid.UUID,
        *,
        board_id: uuid.UUID,
        slug: str | None,
        title: str,
        content: str,
        summary: str | None,
        cover: str | None,
        tags: list[str],
    ) -> uuid.UUID:
        from app.modules.content.write_api import publish_blog_item

        return await publish_blog_item(
            db,
            owner_id,
            board_id=board_id,
            slug=slug,
            title=title,
            content=content,
            summary=summary,
            cover=cover,
            tags=tags,
        )

    async def require_content_item(self, db: AsyncSession, item_id: uuid.UUID) -> None:
        from app.modules.content.write_api import require_content_item

        await require_content_item(db, item_id)

    async def lock_content_item(
        self, db: AsyncSession, item_id: uuid.UUID
    ) -> uuid.UUID | None:
        from app.modules.content.write_api import lock_content_item

        return await lock_content_item(db, item_id)

    async def bump_comment_count(
        self, db: AsyncSession, item_id: uuid.UUID, delta: int
    ) -> int:
        from app.modules.content.write_api import bump_comment_count

        return await bump_comment_count(db, item_id, delta)


class _CommentApiImpl:
    """``core.ports.comment`` 的实现：转发到 comment 域的读口与计数对账。"""

    async def comment_brief(self, db: AsyncSession, comment_id: uuid.UUID) -> Any:
        from app.modules.comment.read_api import comment_brief

        return await comment_brief(db, comment_id)

    async def comment_body(self, db: AsyncSession, comment_id: uuid.UUID) -> str:
        from app.modules.comment.read_api import comment_body

        return await comment_body(db, comment_id)

    def comment_count_subquery(self, outer_column: Any) -> Any:
        from app.modules.comment.read_api import comment_count_subquery

        return comment_count_subquery(outer_column)

    async def reconcile_comment_likes(
        self, db: AsyncSession, item_ids: list[uuid.UUID]
    ) -> int:
        from app.modules.comment.counters import reconcile_comment_likes

        return await reconcile_comment_likes(db, item_ids)

    async def list_comments(
        self, db: AsyncSession, item_id: uuid.UUID, **kw: Any
    ) -> Any:
        from app.modules.comment.service import list_comments

        return await list_comments(db, item_id, **kw)

    async def list_all_comments(
        self, db: AsyncSession, item_id: uuid.UUID, viewer_id: uuid.UUID | None
    ) -> Any:
        from app.modules.comment.service import list_all_comments

        return await list_all_comments(db, item_id, viewer_id)


class _BlogApiImpl:
    """``core.ports.blog`` 的实现：转发到 blog 域的删除写入口。"""

    async def delete_series(
        self,
        db: AsyncSession,
        series_id: uuid.UUID,
        actor_id: uuid.UUID,
        *,
        as_admin: bool = True,
    ) -> uuid.UUID:
        from app.modules.blog.service import delete_series

        return await delete_series(db, series_id, actor_id, as_admin=as_admin)

    async def delete_comment(
        self,
        db: AsyncSession,
        series_id: uuid.UUID,
        comment_id: uuid.UUID,
        actor_id: uuid.UUID,
        *,
        as_admin: bool = True,
    ) -> uuid.UUID:
        from app.modules.blog.service import delete_comment

        return await delete_comment(
            db, series_id, comment_id, actor_id, as_admin=as_admin
        )


class _ColumnsApiImpl:
    """``core.ports.columns`` 的实现：转发到 columns 域的读口。"""

    def search_select(self, term: str) -> Any:
        from app.modules.columns.search_api import search_select

        return search_select(term)

    async def search_count(self, db: AsyncSession, term: str) -> int:
        from app.modules.columns.search_api import count_matching

        return await count_matching(db, term)

    def select_rows_by_ids(self, ids: list[uuid.UUID]) -> Any:
        from app.modules.columns.search_api import select_rows_by_ids

        return select_rows_by_ids(ids)

    def featured_rows(self, *, limit: int) -> Any:
        from app.modules.columns.search_api import featured_rows

        return featured_rows(limit=limit)

    async def pending_column_applications(self, db: AsyncSession) -> tuple[int, Any]:
        from app.modules.columns.read_api import pending_column_applications

        return await pending_column_applications(db)

    async def count_for_user(self, db: AsyncSession, user_id: uuid.UUID) -> int:
        from app.modules.columns.read_api import count_for_user

        return await count_for_user(db, user_id)

    async def column_titles(
        self, db: AsyncSession, column_ids: set[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        from app.modules.columns.read_api import column_titles

        return await column_titles(db, column_ids)

    async def column_board_ids(
        self, db: AsyncSession, column_ids: set[uuid.UUID]
    ) -> dict[uuid.UUID, uuid.UUID | None]:
        from app.modules.columns.read_api import column_board_ids

        return await column_board_ids(db, column_ids)

    async def column_board_id(
        self, db: AsyncSession, column_id: uuid.UUID
    ) -> uuid.UUID | None:
        from app.modules.columns.read_api import column_board_id

        return await column_board_id(db, column_id)

    async def column_exists(self, db: AsyncSession, column_id: uuid.UUID) -> bool:
        from app.modules.columns.read_api import column_exists

        return await column_exists(db, column_id)

    async def column_owner_id(
        self, db: AsyncSession, column_id: uuid.UUID
    ) -> uuid.UUID | None:
        from app.modules.columns.read_api import column_owner_id

        return await column_owner_id(db, column_id)

    async def create_post_application(
        self,
        db: AsyncSession,
        *,
        column_id: uuid.UUID,
        post_id: uuid.UUID,
        account_id: uuid.UUID,
        note: str | None,
    ) -> Any:
        from app.modules.columns.service import create_post_application

        return await create_post_application(
            db,
            column_id=column_id,
            post_id=post_id,
            account_id=account_id,
            note=note,
        )

    def select_feed_source(self, **kwargs: Any) -> Any:
        from app.modules.columns.feed_api import select_source

        return select_source(**kwargs)


class _QaReadImpl:
    """``core.ports.qa`` 的实现：转发到 qa 域的只读口与时间线源。"""

    async def qa_answer_brief(self, db: AsyncSession, answer_id: uuid.UUID) -> Any:
        from app.modules.qa.read_api import qa_answer_brief

        return await qa_answer_brief(db, answer_id)

    async def qa_question_brief(self, db: AsyncSession, question_id: uuid.UUID) -> Any:
        from app.modules.qa.read_api import qa_question_brief

        return await qa_question_brief(db, question_id)

    def select_feed_source(self, **kwargs: Any) -> Any:
        from app.modules.qa.feed_api import select_source

        return select_source(**kwargs)


class _FilesReadImpl:
    async def public_app_files(self, db: AsyncSession, ids: Any) -> dict[str, Any]:
        from app.modules.files.read_api import public_app_files

        return await public_app_files(db, ids)

    """``core.ports.files`` 的实现：转发到 files 域的只读聚合。"""

    async def count_files(self, db: AsyncSession, status: str | None = None) -> int:
        from app.modules.files.read_api import count_files

        return await count_files(db, status)

    async def count_for_user(self, db: AsyncSession, user_id: uuid.UUID) -> int:
        from app.modules.files.read_api import count_for_user

        return await count_for_user(db, user_id)

    async def pending_files(self, db: AsyncSession) -> tuple[int, Any]:
        from app.modules.files.read_api import pending_files

        return await pending_files(db)

    async def file_refs(
        self, db: AsyncSession, file_ids: Any
    ) -> dict[str, dict[str, Any]]:
        from app.modules.files.read_api import file_refs

        return await file_refs(db, file_ids)

    def search_select(self, term: str) -> Any:
        from app.modules.files.search_api import search_select

        return search_select(term)

    def select_public_by_ids(self, ids: list[Any]) -> Any:
        from app.modules.files.search_api import select_public_by_ids

        return select_public_by_ids(ids)

    async def index_doc(self, db: AsyncSession, file_id: Any) -> Any:
        from app.modules.files.search_api import index_doc

        return await index_doc(db, file_id)

    async def index_docs_batch(
        self, db: AsyncSession, *, after_id: Any, limit: int
    ) -> Any:
        from app.modules.files.search_api import index_docs_batch

        return await index_docs_batch(db, after_id=after_id, limit=limit)


def register() -> None:
    """幂等注册：业务模型/任务、错误码、seed 步骤与自有端口实现。"""
    global _registered
    if _registered:
        return

    from app import ports, task_registry
    from app.db import model_registry

    for path in APP_MODEL_MODULES:
        model_registry.register_module(path)
    for path in APP_TASK_MODULES:
        task_registry.register_module(path)

    # 各业务模块错误码（导入即 register() 副作用）
    from app.modules import registry as _modules

    _modules.load_errors()

    ports.install("developer_metadata", _DeveloperMetadataImpl())
    ports.install("content_stats", _ContentStatsImpl())
    ports.install("reports_writer", _ReportsWriterImpl())
    ports.install("notification_writer", _NotificationWriterImpl())
    ports.install("moderation_engine", _ModerationEngineImpl())
    ports.install("projects_read", _ProjectsReadImpl())
    ports.install("exam_read", _ExamReadImpl())
    ports.install("content_admin", _ContentAdminImpl())
    ports.install("admin_guard", _AdminGuardImpl())
    ports.install("feed_fanout", _FeedFanoutImpl())
    ports.install("interaction_read", _InteractionReadImpl())
    ports.install("content_read", _ContentReadImpl())
    ports.install("content_write", _ContentWriteImpl())
    ports.install("comment_api", _CommentApiImpl())
    ports.install("blog_api", _BlogApiImpl())
    ports.install("columns_api", _ColumnsApiImpl())
    ports.install("qa_read", _QaReadImpl())
    from app.modules.chat import read_api as chat_read_api

    ports.install("chat_access", chat_read_api)
    ports.install("files_read", _FilesReadImpl())
    ports.install("account_reader", _AccountReaderImpl())
    ports.install("contribution_reader", _ContributionReaderImpl())
    ports.install("points_writer", _PointsWriterImpl())
    ports.install("points_reader", _PointsReaderImpl())

    _registered = True
