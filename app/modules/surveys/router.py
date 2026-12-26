"""``/sphere/surveys`` 兼容 REST 面（裸 JSON，列表总数放 ``X-Total``）。

``/me`` 必须先于 ``/{survey_id}`` 注册。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import CurrentUser
from app.db.session import get_read_session, get_session
from app.err import BizError, CommonErr
from app.modules.surveys import service
from app.modules.surveys.models import SURVEY_ARCHIVED, SURVEY_PUBLISHED
from app.modules.surveys.schemas import AnswerPayload, SurveyPayload
from app.ports.authz import get_current_user, get_optional_user

router = APIRouter(prefix="/sphere/surveys", tags=["surveys"])


def _base_url(request: Request) -> str:
    return str(request.base_url)


def _uuid_or_404(value: str) -> uuid.UUID:
    parsed = service._parse_uuid(value)
    if parsed is None:
        raise BizError(CommonErr.NOT_FOUND, "问卷不存在")
    return parsed


# ── 固定路径 ──────────────────────────────────────────────────────────


@router.get("/me")
async def my_surveys(
    response: Response,
    request: Request,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    org: str | None = Query(default=None),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    items, total = await service.list_my(
        db,
        account_id=cur.id,
        organization_name=org,
        offset=offset,
        take=take,
        base_url=_base_url(request),
    )
    response.headers["X-Total"] = str(total)
    return items


@router.get("")
@router.get("/", include_in_schema=False)
async def list_public_surveys(
    response: Response,
    request: Request,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    """已发布问卷列表（未按订阅过滤；主要供兼容调用）。"""
    from sqlalchemy import func, select

    from app.modules.surveys.models import Survey

    stmt = select(Survey).where(
        Survey.deleted_at.is_(None), Survey.status == SURVEY_PUBLISHED
    )
    total = int(
        (await db.scalar(select(func.count()).select_from(stmt.subquery()))) or 0
    )
    rows = (
        await db.scalars(
            stmt.order_by(Survey.published_at.desc()).offset(offset).limit(take)
        )
    ).all()
    response.headers["X-Total"] = str(total)
    return [
        await service._with_stats(
            db,
            row,
            viewer_id=cur.id if cur else None,
            base_url=_base_url(request),
        )
        for row in rows
    ]


@router.post("")
async def create_survey(
    request: Request,
    payload: SurveyPayload,
    org: str | None = Query(default=None),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.create_survey(
        db,
        account_id=cur.id,
        organization_name=org,
        payload=payload,
        base_url=_base_url(request),
    )


# ── 单份问卷 ──────────────────────────────────────────────────────────


@router.get("/{survey_id}")
async def get_survey(
    request: Request,
    survey_id: str,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.get_with_stats(
        db,
        survey_id=_uuid_or_404(survey_id),
        viewer_id=cur.id if cur else None,
        base_url=_base_url(request),
    )


@router.patch("/{survey_id}")
async def update_survey(
    request: Request,
    survey_id: str,
    payload: SurveyPayload,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    survey = await service.get_survey(db, _uuid_or_404(survey_id))
    return await service.update_survey(
        db,
        account_id=cur.id,
        survey=survey,
        payload=payload,
        base_url=_base_url(request),
    )


@router.delete("/{survey_id}")
async def delete_survey(
    survey_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    survey = await service.get_survey(db, _uuid_or_404(survey_id))
    await service.delete_survey(db, account_id=cur.id, survey=survey)


@router.post("/{survey_id}/publish")
async def publish_survey(
    request: Request,
    survey_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    survey = await service.get_survey(db, _uuid_or_404(survey_id))
    return await service.set_status(
        db,
        account_id=cur.id,
        survey=survey,
        status=SURVEY_PUBLISHED,
        base_url=_base_url(request),
    )


@router.post("/{survey_id}/archive")
async def archive_survey(
    request: Request,
    survey_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    survey = await service.get_survey(db, _uuid_or_404(survey_id))
    return await service.set_status(
        db,
        account_id=cur.id,
        survey=survey,
        status=SURVEY_ARCHIVED,
        base_url=_base_url(request),
    )


@router.post("/{survey_id}/clone")
async def clone_survey(
    request: Request,
    survey_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    survey = await service.get_survey(db, _uuid_or_404(survey_id))
    return await service.clone_survey(
        db, account_id=cur.id, survey=survey, base_url=_base_url(request)
    )


@router.post("/{survey_id}/answer")
async def submit_answer(
    survey_id: str,
    payload: AnswerPayload,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    survey = await service.get_survey(db, _uuid_or_404(survey_id))
    return await service.submit_answer(
        db, account_id=cur.id, survey=survey, answer=payload.answer
    )


@router.get("/{survey_id}/feedback")
async def survey_feedback(
    response: Response,
    request: Request,
    survey_id: str,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    survey = await service.get_survey(db, _uuid_or_404(survey_id))
    items, total = await service.feedback(
        db,
        account_id=cur.id,
        survey=survey,
        offset=offset,
        take=take,
        base_url=_base_url(request),
    )
    response.headers["X-Total"] = str(total)
    return items


@router.get("/{survey_id}/stats")
async def survey_stats(
    request: Request,
    survey_id: str,
    cur: CurrentUser | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.get_with_stats(
        db,
        survey_id=_uuid_or_404(survey_id),
        viewer_id=cur.id if cur else None,
        base_url=_base_url(request),
    )


@router.get("/{survey_id}/results")
async def survey_results(
    request: Request,
    survey_id: str,
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return await service.get_with_stats(
        db,
        survey_id=_uuid_or_404(survey_id),
        viewer_id=None,
        base_url=_base_url(request),
    )


@router.post("/{survey_id}/answers")
async def submit_answer_alias(
    survey_id: str,
    payload: AnswerPayload = Body(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    survey = await service.get_survey(db, _uuid_or_404(survey_id))
    return await service.submit_answer(
        db, account_id=cur.id, survey=survey, answer=payload.answer
    )
