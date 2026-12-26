"""问卷域业务实现：问卷 CRUD/发布/归档/克隆、作答与统计。

出参按 desktop 的 ``SnSurvey`` / ``SnSurveyWithStats`` / ``SnSurveyAnswer`` 构造。
问题与选项内嵌 JSONB；空 id（或全零 GUID）在写入时生成新 uuid，保证客户端可预填。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.modules.organizations.models import (
    ROLE_MEMBER,
    ROLE_OWNER,
    Organization,
    OrganizationMember,
)
from app.modules.organizations.service import get_organization, require_role
from app.modules.posts.service import (
    _account_dict,
    _account_publisher_dict,
    _publisher_dict,
)
from app.modules.surveys.models import (
    SURVEY_ARCHIVED,
    SURVEY_DRAFT,
    SURVEY_PUBLISHED,
    Survey,
    SurveyAnswer,
)
from app.modules.surveys.schemas import SurveyPayload
from app.ports.snapshot import get_user_snapshot_batch

_ZERO_GUID = "00000000-0000-0000-0000-000000000000"

#: 问卷题型（与 SnSurveyQuestionType 一致）。
TYPE_SINGLE = 0
TYPE_MULTI = 1
TYPE_YES_NO = 2
TYPE_RATING = 3
TYPE_FREE_TEXT = 4


def _parse_uuid(value: str | uuid.UUID | None) -> uuid.UUID | None:
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _new_id(value: str | None) -> str:
    if not value or value == _ZERO_GUID:
        return str(uuid.uuid4())
    parsed = _parse_uuid(value)
    return str(parsed) if parsed is not None else str(uuid.uuid4())


def _file_ref(file_id: str) -> dict[str, Any]:
    return {"id": file_id, "name": ""}


def _normalize_questions(
    payload: SurveyPayload, *, regenerate: bool = False
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for question in sorted(payload.questions, key=lambda q: q.order):
        qid = str(uuid.uuid4()) if regenerate else _new_id(question.id)
        options = None
        if question.type in (TYPE_SINGLE, TYPE_MULTI):
            options = [
                {
                    "id": str(uuid.uuid4())
                    if regenerate
                    else _new_id(option.id),
                    "label": option.label,
                    "description": option.description,
                    "order": option.order,
                }
                for option in (question.options or [])
            ]
        result.append(
            {
                "id": qid,
                "type": question.type,
                "options": options,
                "title": question.title,
                "description": question.description,
                "order": question.order,
                "is_required": question.is_required,
                "max_selections": question.max_selections,
                "max_length": question.max_length,
                "min_value": question.min_value,
                "max_value": question.max_value,
                "attachments": [
                    _file_ref(fid) for fid in question.attachments
                ],
            }
        )
    return result


def _owner_id(survey: Survey) -> uuid.UUID:
    return survey.organization_id or survey.account_id


async def _require_survey_owner(
    db: AsyncSession, survey: Survey, account_id: uuid.UUID
) -> None:
    if survey.organization_id is not None:
        organization = await db.scalar(
            select(Organization).where(Organization.id == survey.organization_id)
        )
        if organization is None:
            raise BizError(CommonErr.NOT_FOUND, "组织不存在")
        await require_role(db, organization, account_id, ROLE_MEMBER)
        return
    if survey.account_id != account_id:
        raise BizError(CommonErr.FORBIDDEN, "没有该问卷的权限")


def _survey_dict(
    survey: Survey,
    publisher: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "id": str(survey.id),
        "questions": survey.questions or [],
        "title": survey.title,
        "description": survey.description,
        "ended_at": survey.ended_at,
        "publisher_id": str(_owner_id(survey)),
        "publisher": publisher,
        "status": survey.status,
        "published_at": survey.published_at,
        "notify_subscribers": survey.notify_subscribers,
        "is_anonymous": survey.is_anonymous,
        "hide_results": survey.hide_results,
        "attachments": [_file_ref(fid) for fid in (survey.attachments or [])],
        "created_at": survey.created_at,
        "updated_at": survey.updated_at,
        "deleted_at": survey.deleted_at,
    }


async def _survey_owners(
    db: AsyncSession, surveys: list[Survey], base_url: str
) -> dict[uuid.UUID, dict[str, Any]]:
    org_ids = {s.organization_id for s in surveys if s.organization_id is not None}
    account_ids = {
        s.account_id for s in surveys if s.organization_id is None
    }
    org_rows = (
        (
            await db.scalars(
                select(Organization).where(Organization.id.in_(org_ids))
            )
        ).all()
        if org_ids
        else []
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
    owner_by_org = {owner.organization_id: owner.account_id for owner in owners}
    snapshots = await get_user_snapshot_batch(
        db,
        user_ids=list(account_ids | {owner.account_id for owner in owners}),
    )
    result: dict[uuid.UUID, dict[str, Any]] = {
        organization.id: _publisher_dict(
            organization,
            snapshots.get(owner_by_org.get(organization.id, uuid.UUID(int=0))),
            base_url,
        )
        for organization in org_rows
    }
    for account_id in account_ids:
        result[account_id] = _account_publisher_dict(
            snapshots.get(account_id), account_id, base_url
        )
    return result


def _answer_dict(
    answer: SurveyAnswer, account: dict[str, Any] | None
) -> dict[str, Any]:
    return {
        "id": str(answer.id),
        "answer": answer.answer or {},
        "account_id": str(answer.account_id),
        "survey_id": str(answer.survey_id),
        "account": account,
        "created_at": answer.created_at,
        "updated_at": answer.updated_at,
        "deleted_at": answer.deleted_at,
    }


async def _account_out(
    db: AsyncSession, account_id: uuid.UUID, base_url: str
) -> dict[str, Any]:
    snapshot = (
        await get_user_snapshot_batch(db, user_ids=[account_id])
    ).get(account_id)
    return _account_dict(snapshot, account_id, timestamp=now_iso(), base_url=base_url)


def _stats(
    questions: list[dict[str, Any]], answers: list[SurveyAnswer]
) -> dict[str, Any]:
    stats: dict[str, Any] = {}
    for question in questions:
        qid = question["id"]
        qtype = question.get("type", 0)
        if qtype == TYPE_FREE_TEXT:
            continue
        if qtype == TYPE_SINGLE:
            counts: dict[str, int] = {
                option["id"]: 0 for option in question.get("options") or []
            }
            for answer in answers:
                value = (answer.answer or {}).get(qid)
                if isinstance(value, str):
                    counts[value] = counts.get(value, 0) + 1
            stats[qid] = counts
        elif qtype == TYPE_MULTI:
            counts = {
                option["id"]: 0 for option in question.get("options") or []
            }
            for answer in answers:
                value = (answer.answer or {}).get(qid)
                if isinstance(value, list):
                    for item in value:
                        if isinstance(item, str):
                            counts[item] = counts.get(item, 0) + 1
            stats[qid] = counts
        elif qtype == TYPE_YES_NO:
            yes = no = 0
            for answer in answers:
                value = (answer.answer or {}).get(qid)
                if isinstance(value, bool):
                    if value:
                        yes += 1
                    else:
                        no += 1
            stats[qid] = {"true": yes, "false": no}
        elif qtype == TYPE_RATING:
            numbers: list[float] = []
            for answer in answers:
                value = (answer.answer or {}).get(qid)
                if isinstance(value, (int, float)) and not isinstance(
                    value, bool
                ):
                    numbers.append(float(value))
            stats[qid] = {
                "rating": (sum(numbers) / len(numbers)) if numbers else 0.0
            }
    return stats


async def _answers_for(
    db: AsyncSession, survey_id: uuid.UUID
) -> list[SurveyAnswer]:
    return list(
        (
            await db.scalars(
                select(SurveyAnswer)
                .where(
                    SurveyAnswer.survey_id == survey_id,
                    SurveyAnswer.deleted_at.is_(None),
                )
                .order_by(SurveyAnswer.created_at.asc())
            )
        ).all()
    )


async def _with_stats(
    db: AsyncSession,
    survey: Survey,
    *,
    viewer_id: uuid.UUID | None,
    base_url: str,
) -> dict[str, Any]:
    owners = await _survey_owners(db, [survey], base_url)
    data = _survey_dict(survey, owners.get(_owner_id(survey)))
    answers = await _answers_for(db, survey.id)
    data["stats"] = _stats(survey.questions or [], answers)
    user_answer = None
    if viewer_id is not None:
        user_answer = next(
            (row for row in answers if row.account_id == viewer_id), None
        )
    if user_answer is not None:
        account = None
        if not survey.is_anonymous:
            account = await _account_out(db, user_answer.account_id, base_url)
        data["user_answer"] = _answer_dict(user_answer, account)
    else:
        data["user_answer"] = None
    return data


async def _dict_with_publisher(
    db: AsyncSession, survey: Survey, base_url: str
) -> dict[str, Any]:
    owners = await _survey_owners(db, [survey], base_url)
    return _survey_dict(survey, owners.get(_owner_id(survey)))


async def get_survey(db: AsyncSession, survey_id: uuid.UUID) -> Survey:
    survey = await db.scalar(
        select(Survey).where(
            Survey.id == survey_id, Survey.deleted_at.is_(None)
        )
    )
    if survey is None:
        raise BizError(CommonErr.NOT_FOUND, "问卷不存在")
    return survey


async def get_with_stats(
    db: AsyncSession,
    *,
    survey_id: uuid.UUID,
    viewer_id: uuid.UUID | None,
    base_url: str,
) -> dict[str, Any]:
    survey = await get_survey(db, survey_id)
    return await _with_stats(
        db, survey, viewer_id=viewer_id, base_url=base_url
    )


async def list_my(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    organization_name: str | None,
    offset: int,
    take: int,
    base_url: str,
) -> tuple[list[dict[str, Any]], int]:
    stmt = select(Survey).where(Survey.deleted_at.is_(None))
    if organization_name is not None:
        organization = await get_organization(db, organization_name)
        await require_role(db, organization, account_id, ROLE_MEMBER)
        stmt = stmt.where(Survey.organization_id == organization.id)
    else:
        stmt = stmt.where(
            Survey.account_id == account_id, Survey.organization_id.is_(None)
        )
    total = int(
        (await db.scalar(select(func.count()).select_from(stmt.subquery()))) or 0
    )
    rows = (
        await db.scalars(
            stmt.order_by(Survey.updated_at.desc()).offset(offset).limit(take)
        )
    ).all()
    items = [
        await _with_stats(
            db, row, viewer_id=account_id, base_url=base_url
        )
        for row in rows
    ]
    return items, total


async def create_survey(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    organization_name: str | None,
    payload: SurveyPayload,
    base_url: str,
) -> dict[str, Any]:
    organization = None
    if organization_name:
        organization = await get_organization(db, organization_name)
        await require_role(db, organization, account_id, ROLE_MEMBER)
    survey = Survey(
        organization_id=organization.id if organization is not None else None,
        account_id=account_id,
        title=payload.title,
        description=payload.description,
        status=SURVEY_DRAFT,
        ended_at=payload.ended_at,
        notify_subscribers=payload.notify_subscribers,
        is_anonymous=payload.is_anonymous,
        hide_results=payload.hide_results,
        questions=_normalize_questions(payload),
        attachments=list(payload.attachments),
    )
    db.add(survey)
    await db.commit()
    return await _dict_with_publisher(db, survey, base_url)


async def update_survey(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    survey: Survey,
    payload: SurveyPayload,
    base_url: str,
) -> dict[str, Any]:
    await _require_survey_owner(db, survey, account_id)
    survey.title = payload.title
    survey.description = payload.description
    if payload.clear_ended_at:
        survey.ended_at = None
    elif payload.ended_at is not None:
        survey.ended_at = payload.ended_at
    survey.notify_subscribers = payload.notify_subscribers
    survey.is_anonymous = payload.is_anonymous
    survey.hide_results = payload.hide_results
    survey.questions = _normalize_questions(payload)
    survey.attachments = list(payload.attachments)
    await db.commit()
    return await _dict_with_publisher(db, survey, base_url)


async def delete_survey(
    db: AsyncSession, *, account_id: uuid.UUID, survey: Survey
) -> None:
    await _require_survey_owner(db, survey, account_id)
    survey.deleted_at = now_iso()
    await db.commit()


async def set_status(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    survey: Survey,
    status: int,
    base_url: str,
) -> dict[str, Any]:
    await _require_survey_owner(db, survey, account_id)
    survey.status = status
    if status == SURVEY_PUBLISHED and survey.published_at is None:
        survey.published_at = now_iso()
    await db.commit()
    return await _dict_with_publisher(db, survey, base_url)


async def clone_survey(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    survey: Survey,
    base_url: str,
) -> dict[str, Any]:
    await _require_survey_owner(db, survey, account_id)
    clone = Survey(
        organization_id=survey.organization_id,
        account_id=account_id,
        title=survey.title,
        description=survey.description,
        status=SURVEY_DRAFT,
        ended_at=survey.ended_at,
        notify_subscribers=survey.notify_subscribers,
        is_anonymous=survey.is_anonymous,
        hide_results=survey.hide_results,
        questions=[
            {
                **question,
                "id": str(uuid.uuid4()),
                "options": [
                    {**option, "id": str(uuid.uuid4())}
                    for option in (question.get("options") or [])
                ]
                if question.get("options") is not None
                else None,
            }
            for question in (survey.questions or [])
        ],
        attachments=list(survey.attachments or []),
    )
    db.add(clone)
    await db.commit()
    return await _dict_with_publisher(db, clone, base_url)


async def submit_answer(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    survey: Survey,
    answer: dict[str, Any],
) -> dict[str, Any]:
    if survey.status == SURVEY_ARCHIVED:
        raise BizError(CommonErr.CONFLICT, "问卷已归档")
    question_ids = {question["id"] for question in survey.questions or []}
    filtered = {
        key: value for key, value in answer.items() if key in question_ids
    }
    row = await db.scalar(
        select(SurveyAnswer).where(
            SurveyAnswer.survey_id == survey.id,
            SurveyAnswer.account_id == account_id,
            SurveyAnswer.deleted_at.is_(None),
        )
    )
    if row is None:
        row = SurveyAnswer(
            survey_id=survey.id,
            account_id=account_id,
            answer=filtered,
        )
        db.add(row)
    else:
        row.answer = filtered
    await db.commit()
    return _answer_dict(row, None)


async def feedback(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    survey: Survey,
    offset: int,
    take: int,
    base_url: str,
) -> tuple[list[dict[str, Any]], int]:
    await _require_survey_owner(db, survey, account_id)
    stmt = select(SurveyAnswer).where(
        SurveyAnswer.survey_id == survey.id,
        SurveyAnswer.deleted_at.is_(None),
    )
    total = int(
        (await db.scalar(select(func.count()).select_from(stmt.subquery()))) or 0
    )
    rows = (
        await db.scalars(
            stmt.order_by(SurveyAnswer.created_at.desc())
            .offset(offset)
            .limit(take)
        )
    ).all()
    accounts: dict[uuid.UUID, dict[str, Any]] = {}
    if not survey.is_anonymous:
        account_ids = list({row.account_id for row in rows})
        snapshots = await get_user_snapshot_batch(db, user_ids=account_ids)
        for row in rows:
            accounts[row.account_id] = _account_dict(
                snapshots.get(row.account_id),
                row.account_id,
                timestamp=row.created_at,
                base_url=base_url,
            )
    return [
        _answer_dict(row, accounts.get(row.account_id)) for row in rows
    ], total


async def survey_stats(
    db: AsyncSession, organization_ids: list[uuid.UUID]
) -> int:
    """组织的问卷数（创作者统计用）。"""
    if not organization_ids:
        return 0
    return int(
        (
            await db.scalar(
                select(func.count())
                .select_from(Survey)
                .where(
                    Survey.organization_id.in_(organization_ids),
                    Survey.deleted_at.is_(None),
                )
            )
        )
        or 0
    )
