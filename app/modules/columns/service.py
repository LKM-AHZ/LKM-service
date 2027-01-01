"""专栏（columns）域服务：专栏申请、审核、连载发布与读口。

步骤 9 切片 3 自 ``content.service`` 的「columns 子域」整段迁出，业务语义逐字保留：
申请同一用户仅一条 pending、被拒后 24h 冷却（429 + Retry-After）、审核通过自动建专栏
并 bump 集合版本、列表读缓存按集合版本失效。

专栏连载已收敛到统一内容表 ``content_items``（``content_type='column_post'``）：
本域不持有连载 ORM，发布/列表/详情均经 ``app.ports.content`` 端口，与论坛、搜索、
评论、订阅共用同一份内容。
"""

from __future__ import annotations

import datetime as _dt
import json
import math
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.cache import (
    TTL_ITEM_S,
    TTL_LIST_S,
    bump_collection_version,
    cached_read,
    collection_version,
    make_key,
)
from app.common import PageData, paginate_offset, paginate_pages
from app.db.base import now_iso
from app.db.repository import DbSession
from app.err import BizError, ErrCode
from app.modules.columns.column_models import (
    COLUMN_TABLE_PLAN,
    ColumnApplicationStatus,
    ColumnStatus,
)
from app.modules.columns.errors import ColumnErr
from app.modules.columns.models import Column, ColumnApplication, ColumnPostApplication
from app.modules.columns.repository import (
    ColumnApplicationRepository,
    ColumnRepository,
)
from app.modules.columns.schemas import (
    ColumnApplicationCreate,
    ColumnApplicationInfo,
    ColumnApplicationReview,
    ColumnInfo,
    ColumnPostApplicationInfo,
    ColumnPostApplicationReview,
    ColumnPostCreate,
    ColumnPostInfo,
)
from app.ports import content as content_port
from app.ports.audit import record_audit


def get_column_plan() -> dict[str, Any]:
    return {
        "status": "implemented",
        "tables": COLUMN_TABLE_PLAN,
        "next_steps": [
            "扩展专栏检索能力",
        ],
    }


APPLICATION_COOLDOWN = _dt.timedelta(hours=24)


def _assert_reapply_allowed(
    reviewed_at: _dt.datetime | None,
    errcode: ErrCode,
    now: _dt.datetime,
) -> None:
    """被拒后 24h 冷却：未到期抛 429 并带 ``Retry-After``（秒）。"""
    if reviewed_at is None:
        return
    until = reviewed_at + APPLICATION_COOLDOWN
    if until <= now:
        return
    retry_after = max(1, math.ceil((until - now).total_seconds()))
    hours = max(1, math.ceil(retry_after / 3600))
    raise BizError(
        errcode,
        f"上次申请被拒，约 {hours} 小时后可重新申请",
        headers={"Retry-After": str(retry_after)},
    )


async def create_application(
    db: DbSession, user_id: uuid.UUID, info: ColumnApplicationCreate
) -> ColumnApplicationInfo:
    """提交专栏申请：同一用户仅一条 pending，被拒后 24h 冷却。"""
    repo = ColumnApplicationRepository(db)
    now = now_iso()
    if await repo.has_pending(user_id):
        raise BizError(ColumnErr.APPLICATION_PENDING_EXISTS)
    latest = await repo.latest_rejected(user_id)
    if latest is not None:
        _assert_reapply_allowed(latest.reviewed_at, ColumnErr.APPLICATION_COOLDOWN, now)
    try:
        # 唯一索引兜底并发双提交：只回滚这一条插入，不污染调用方事务。
        async with db.begin_nested():
            app = await repo.create(
                user_id=user_id,
                title=info.title,
                description=info.description,
                reason=info.reason,
            )
    except IntegrityError:
        raise BizError(ColumnErr.APPLICATION_PENDING_EXISTS) from None
    return ColumnApplicationInfo.model_validate(app)


async def list_applications(
    db: DbSession,
    page: int = 1,
    limit: int | None = None,
    status: str | None = None,
) -> PageData[ColumnApplicationInfo]:
    """申请列表，统一返回 ``PageData``。``status`` 可为待审/通过/驳回过滤。"""
    repo = ColumnApplicationRepository(db)
    conditions = (ColumnApplication.status == status,) if status is not None else ()
    total = await repo.count(*conditions)
    apps = await repo.list_page(
        offset=paginate_offset(page, limit) if limit is not None else None,
        limit=limit,
        status=status,
    )
    return PageData(
        items=[ColumnApplicationInfo.model_validate(a) for a in apps],
        total=total,
        page=page,
        pages=paginate_pages(total, limit) if limit else (1 if total else 0),
    )


async def list_my_column_applications(
    db: DbSession, user_id: uuid.UUID
) -> list[ColumnApplicationInfo]:
    """申请人视角：本人提交的专栏申请（状态 / 审核意见 / 提交与审核时间）。"""
    rows = await ColumnApplicationRepository(db).list_for_user(user_id)
    return [ColumnApplicationInfo.model_validate(row) for row in rows]


async def get_application(
    db: DbSession, application_id: uuid.UUID
) -> ColumnApplicationInfo:
    return ColumnApplicationInfo.model_validate(
        await ColumnApplicationRepository(db).get_or_raise(
            application_id, ColumnErr.APPLICATION_NOT_FOUND
        )
    )


async def review_application(
    db: DbSession,
    application_id: uuid.UUID,
    info: ColumnApplicationReview,
    reviewer_id: uuid.UUID,
) -> dict[str, Any]:
    app_repo = ColumnApplicationRepository(db)
    app = await app_repo.get_or_raise(application_id, ColumnErr.APPLICATION_NOT_FOUND)

    # 已审幂等：非 PENDING 状态拒绝再次审批（防状态翻转/重复审批）
    if app.status != ColumnApplicationStatus.PENDING:
        raise BizError(ColumnErr.APPLICATION_ALREADY_REVIEWED)

    app.status = info.status
    app.reviewer_id = reviewer_id
    app.review_note = info.review_note
    app.reviewed_at = now_iso()
    await app_repo.flush()

    column = None
    if info.status == ColumnApplicationStatus.APPROVED:
        column = await _ensure_column_for_application(db, app)

    await record_audit(
        db,
        reviewer_id,
        "review_column_application",
        detail=json.dumps(
            {
                "target_type": "column_application",
                "target_id": str(app.id),
                "applicant_id": str(app.user_id),
                "decision": info.status.value,
                "reason": info.review_note,
                "previous_status": ColumnApplicationStatus.PENDING.value,
                "at": now_iso().isoformat(),
            },
            ensure_ascii=False,
        ),
    )
    return {
        "application": ColumnApplicationInfo.model_validate(app).model_dump(),
        "column": column.model_dump() if column else None,
    }


async def list_columns(
    db: DbSession, page: int = 1, limit: int | None = None
) -> PageData[ColumnInfo]:
    ver = await collection_version("columns")

    async def _load() -> dict[str, Any]:
        repo = ColumnRepository(db)
        total = await repo.count()
        cols = await repo.list_page(
            offset=paginate_offset(page, limit) if limit is not None else None,
            limit=limit,
        )
        return PageData(
            items=[ColumnInfo.model_validate(c).model_dump() for c in cols],
            total=total,
            page=page,
            pages=paginate_pages(total, limit) if limit else (1 if total else 0),
        ).model_dump(mode="json")

    payload = await cached_read(
        make_key("columns:list", ver, page, limit), TTL_LIST_S, _load
    )
    # cached_read 返回 PageData 的 dict，转回 schema
    return PageData(
        items=[ColumnInfo.model_validate(c) for c in payload["items"]],
        total=payload["total"],
        page=payload["page"],
        pages=payload["pages"],
    )


async def get_column(db: DbSession, column_id: uuid.UUID) -> ColumnInfo:
    async def _load() -> dict[str, Any]:
        return ColumnInfo.model_validate(
            await ColumnRepository(db).get_or_raise(column_id, ColumnErr.NOT_FOUND)
        ).model_dump()

    payload = await cached_read(make_key("columns:by_id", column_id), TTL_ITEM_S, _load)
    return ColumnInfo.model_validate(payload)


async def get_column_by_slug(db: DbSession, slug: str) -> ColumnInfo:
    async def _load() -> dict[str, Any]:
        return ColumnInfo.model_validate(
            await ColumnRepository(db).get_one_or_raise(
                ColumnErr.NOT_FOUND, Column.slug == slug
            )
        ).model_dump()

    payload = await cached_read(make_key("columns:by_slug", slug), TTL_ITEM_S, _load)
    return ColumnInfo.model_validate(payload)


async def get_column_features(db: DbSession, column_id: uuid.UUID) -> dict[str, bool]:
    """专栏资源级功能开关；不存在抛 ``ColumnErr.NOT_FOUND``（404）。"""
    column = await ColumnRepository(db).get_or_raise(column_id, ColumnErr.NOT_FOUND)
    return dict(column.features or {})


async def update_column_features(
    db: DbSession, column_id: uuid.UUID, patch: dict[str, bool]
) -> dict[str, bool]:
    """合并写入功能开关（只覆盖请求给出的键），返回合并后的全量。"""
    column = await ColumnRepository(db).get_or_raise(column_id, ColumnErr.NOT_FOUND)
    column.features = {**(column.features or {}), **patch}
    await db.flush()
    return dict(column.features)


async def create_post(
    db: DbSession, column_id: uuid.UUID, info: ColumnPostCreate, author_id: uuid.UUID
) -> ColumnPostInfo:
    """发布专栏连载：写统一内容表（content_items），并保留专栏发布积分事件。"""
    await ColumnRepository(db).get_or_raise(column_id, ColumnErr.NOT_FOUND)
    # 连载本体落 content_items（含板块发言准入/内容事件/指标），本域只保留专栏侧积分事件。
    payload = await content_port.create_column_post(
        db,
        column_id=column_id,
        author_id=author_id,
        title=info.title,
        summary=info.summary,
        content=info.content,
    )
    from app.ports import points

    await points.enqueue_event(db, author_id, "column_published", str(payload["id"]))
    return ColumnPostInfo.model_validate(payload)


async def list_posts(
    db: DbSession, column_id: uuid.UUID, page: int = 1, limit: int | None = None
) -> PageData[ColumnPostInfo]:
    """专栏下连载分页（不传 limit 时为全量，沿用既有语义）。"""
    await ColumnRepository(db).get_or_raise(column_id, ColumnErr.NOT_FOUND)
    offset = paginate_offset(page, limit) if limit is not None else 0
    # 全量调用（limit None）时取一个足够大的上限，避免 Postgres 无 LIMIT 的无限读。
    fetch_limit = limit if limit is not None else max(1, 10_000)
    rows, total = await content_port.list_column_posts(
        db, column_id, offset=offset, limit=fetch_limit
    )
    return PageData(
        items=[ColumnPostInfo.model_validate(p) for p in rows],
        total=total,
        page=page,
        pages=paginate_pages(total, limit) if limit else (1 if total else 0),
    )


async def get_post(
    db: DbSession, post_id: uuid.UUID, column_id: uuid.UUID | None = None
) -> ColumnPostInfo:
    payload = await content_port.get_column_post(db, post_id, column_id)
    if payload is None:
        raise BizError(ColumnErr.POST_NOT_FOUND)
    return ColumnPostInfo.model_validate(payload)


async def _ensure_column_for_application(
    db: DbSession, application: ColumnApplication
) -> ColumnInfo:
    repo = ColumnRepository(db)
    col = await repo.get_by_application(application.id)
    if col:
        return ColumnInfo.model_validate(col)

    col = await repo.create(
        owner_id=application.user_id,
        application_id=application.id,
        title=application.title,
        description=application.description,
    )
    # 集合新增：升级列列表版本号，使旧分页缓存立即失效（写后读一致）
    await bump_collection_version("columns")
    return ColumnInfo.model_validate(col)


# ————— 文章投稿申请（columnMode=apply 的落库与审核）—————


async def _get_column_or_raise(db: DbSession, column_id: uuid.UUID) -> Column:
    col = await db.get(Column, column_id)
    if col is None or col.status != ColumnStatus.ACTIVE:
        raise BizError(ColumnErr.NOT_FOUND)
    return col


async def create_post_application(
    db: DbSession,
    *,
    column_id: uuid.UUID,
    post_id: uuid.UUID,
    account_id: uuid.UUID,
    note: str | None,
) -> ColumnPostApplicationInfo:
    """落一条待审投稿；同一帖子已有 pending 时改投目标/更新说明。

    只在帖子里把文章挂到专栏（``posts.column_id``）等待审核通过后写入，
    申请期间不影响帖子的正常展示。
    """
    from app.modules.posts.models import Post

    column = await _get_column_or_raise(db, column_id)
    if column.owner_id == account_id:
        raise BizError(ColumnErr.POST_APPLICATION_SELF)
    post = await db.get(Post, post_id)
    if post is None or post.deleted_at is not None:
        raise BizError(ColumnErr.POST_NOT_FOUND)
    if post.account_id != account_id:
        raise BizError(ColumnErr.POST_APPLICATION_FORBIDDEN)

    existing = (
        await db.scalars(
            select(ColumnPostApplication).where(
                ColumnPostApplication.post_id == post_id,
                ColumnPostApplication.status == ColumnApplicationStatus.PENDING,
            )
        )
    ).first()
    if existing is not None:
        existing.column_id = column_id
        existing.note = note
        await db.flush()
        return ColumnPostApplicationInfo.model_validate(existing)

    try:
        # 部分唯一索引兜底并发双提交：只回滚这一条插入，不污染调用方事务。
        async with db.begin_nested():
            app = ColumnPostApplication(
                column_id=column_id,
                post_id=post_id,
                account_id=account_id,
                note=note,
            )
            db.add(app)
            await db.flush()
    except IntegrityError:
        raise BizError(ColumnErr.POST_APPLICATION_EXISTS) from None
    return ColumnPostApplicationInfo.model_validate(app)


async def get_post_application(
    db: DbSession, application_id: uuid.UUID
) -> ColumnPostApplicationInfo:
    app = await db.get(ColumnPostApplication, application_id)
    if app is None:
        raise BizError(ColumnErr.POST_APPLICATION_NOT_FOUND)
    return ColumnPostApplicationInfo.model_validate(app)


async def list_my_post_applications(
    db: DbSession, account_id: uuid.UUID
) -> list[ColumnPostApplicationInfo]:
    """投稿人视角：本人提交的文章投稿申请。"""
    rows = (
        await db.scalars(
            select(ColumnPostApplication)
            .where(ColumnPostApplication.account_id == account_id)
            .order_by(ColumnPostApplication.created_at.desc())
        )
    ).all()
    return [ColumnPostApplicationInfo.model_validate(row) for row in rows]


async def list_column_post_applications(
    db: DbSession,
    *,
    reviewer_id: uuid.UUID,
    column_id: uuid.UUID,
    status: str | None = None,
    page: int = 1,
    limit: int | None = None,
) -> PageData[ColumnPostApplicationInfo]:
    """主理人视角：某专栏下的投稿申请（仅主理人可见）。"""
    column = await _get_column_or_raise(db, column_id)
    if column.owner_id != reviewer_id:
        raise BizError(ColumnErr.POST_APPLICATION_FORBIDDEN)
    conditions = [ColumnPostApplication.column_id == column_id]
    if status is not None:
        conditions.append(ColumnPostApplication.status == status)
    total = int(
        (
            await db.scalar(
                select(func.count()).select_from(ColumnPostApplication).where(*conditions)
            )
        )
        or 0
    )
    stmt = (
        select(ColumnPostApplication)
        .where(*conditions)
        .order_by(ColumnPostApplication.created_at.desc())
    )
    if limit is not None:
        stmt = stmt.offset(paginate_offset(page, limit)).limit(limit)
    rows = (await db.scalars(stmt)).all()
    return PageData(
        items=[ColumnPostApplicationInfo.model_validate(row) for row in rows],
        total=total,
        page=page,
        pages=paginate_pages(total, limit) if limit else (1 if total else 0),
    )


async def review_post_application(
    db: DbSession,
    application_id: uuid.UUID,
    info: ColumnPostApplicationReview,
    reviewer_id: uuid.UUID,
) -> ColumnPostApplicationInfo:
    """主理人审核投稿：通过即把帖子挂上专栏（``posts.column_id``）。"""
    from app.modules.posts.models import Post

    app = await db.get(ColumnPostApplication, application_id)
    if app is None:
        raise BizError(ColumnErr.POST_APPLICATION_NOT_FOUND)
    column = await _get_column_or_raise(db, app.column_id)
    if column.owner_id != reviewer_id:
        raise BizError(ColumnErr.POST_APPLICATION_FORBIDDEN)
    if app.status != ColumnApplicationStatus.PENDING:
        raise BizError(ColumnErr.POST_APPLICATION_ALREADY_REVIEWED)

    app.status = info.status
    app.reviewer_id = reviewer_id
    app.review_note = info.review_note
    app.reviewed_at = now_iso()
    if info.status == ColumnApplicationStatus.APPROVED:
        post = await db.get(Post, app.post_id)
        if post is None or post.deleted_at is not None:
            raise BizError(ColumnErr.POST_NOT_FOUND)
        post.column_id = app.column_id
    await db.flush()

    await record_audit(
        db,
        reviewer_id,
        "review_column_post_application",
        detail=json.dumps(
            {
                "target_type": "column_post_application",
                "target_id": str(app.id),
                "column_id": str(app.column_id),
                "post_id": str(app.post_id),
                "applicant_id": str(app.account_id),
                "decision": info.status.value,
                "reason": info.review_note,
                "previous_status": ColumnApplicationStatus.PENDING.value,
                "at": now_iso().isoformat(),
            },
            ensure_ascii=False,
        ),
    )
    return ColumnPostApplicationInfo.model_validate(app)
