"""问卷域业务实现：问卷 CRUD/发布/归档/克隆、作答与统计。

出参按 desktop 的 ``SnSurvey`` / ``SnSurveyWithStats`` / ``SnSurveyAnswer`` 构造。
问题与选项内嵌 JSONB；空 id（或全零 GUID）在写入时生成新 uuid，保证客户端可预填。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.posts.service import _account_dict, _publisher_dict
from app.modules.publisher.models import ROLE_OWNER, Publisher, PublisherMember
from app.modules.publisher.service import get_publisher, require_role
from app.modules.surveys.models import (
    SURVEY_ARCHIVED,
    SURVEY_DRAFT,
    SURVEY_PUBLISHED,
    Survey,
    SurveyAnswer,
)
from app.modules.surveys.schemas import SurveyPayload
from core.db.base import now_iso
from core.err import BizError, CommonErr
from core.ports.snapshot import get_user_snapshot_batch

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


async def _publisher_of(db: AsyncSession, survey: Survey) -> Publisher:
    publisher = await db.scalar(
        select(Publisher).where(Publisher.id == survey.publisher_id)
    )
    if publisher is None:
        raise BizError(CommonErr.NOT_FOUND, "发布者不存在")
    return publisher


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
        "publisher_id": str(survey.publisher_id),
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


async def _publishers(
    db: AsyncSession, publisher_ids: list[uuid.UUID], base_url: str
) -> dict[uuid.UUID, dict[str, Any]]:
    if not publisher_ids:
        return {}
    rows = (
        await db.scalars(
            select(Publisher).where(Publisher.id.in_(publisher_ids))
        )
    ).all()
    owners = (
        await db.scalars(
            select(PublisherMember).where(
                PublisherMember.publisher_id.in_(publisher_ids),
                PublisherMember.role == ROLE_OWNER,
                PublisherMember.joined_at.is_not(None),
            )
        )
    ).all()
    owner_by_publisher = {owner.publisher_id: owner.account_id for owner in owners}
    snapshots = await get_user_snapshot_batch(
        db, user_ids=list({owner.account_id for owner in owners})
    )
    return {
        publisher.id: _publisher_dict(
            publisher,
            snapshots.get(owner_by_publisher.get(publisher.id, uuid.UUID(int=0))),
            base_url,
        )
        for publisher in rows
    }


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
    publishers = await _publishers(db, [survey.publisher_id], base_url)
    data = _survey_dict(survey, publishers.get(survey.publisher_id))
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
    publishers = await _publishers(db, [survey.publisher_id], base_url)
    return _survey_dict(survey, publishers.get(survey.publisher_id))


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
    publisher_name: str | None,
    offset: int,
    take: int,
    base_url: str,
) -> tuple[list[dict[str, Any]], int]:
    stmt = select(Survey).where(Survey.deleted_at.is_(None))
    if publisher_name is not None:
        publisher = await get_publisher(db, publisher_name)
        await require_role(db, publisher, account_id, 0)
        stmt = stmt.where(Survey.publisher_id == publisher.id)
    else:
        stmt = stmt.where(Survey.account_id == account_id)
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
    publisher_name: str,
    payload: SurveyPayload,
    base_url: str,
) -> dict[str, Any]:
    publisher = await get_publisher(db, publisher_name)
    await require_role(db, publisher, account_id, 0)
    survey = Survey(
        publisher_id=publisher.id,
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
    publisher = await _publisher_of(db, survey)
    await require_role(db, publisher, account_id, 0)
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
    publisher = await _publisher_of(db, survey)
    await require_role(db, publisher, account_id, 0)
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
    publisher = await _publisher_of(db, survey)
    await require_role(db, publisher, account_id, 0)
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
    publisher = await _publisher_of(db, survey)
    await require_role(db, publisher, account_id, 0)
    clone = Survey(
        publisher_id=survey.publisher_id,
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
    publisher = await _publisher_of(db, survey)
    await require_role(db, publisher, account_id, 0)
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
    db: AsyncSession, publisher_ids: list[uuid.UUID]
) -> int:
    """发布者的问卷数（创作者统计用）。"""
    if not publisher_ids:
        return 0
    return int(
        (
            await db.scalar(
                select(func.count())
                .select_from(Survey)
                .where(
                    Survey.publisher_id.in_(publisher_ids),
                    Survey.deleted_at.is_(None),
                )
            )
        )
        or 0
    )
