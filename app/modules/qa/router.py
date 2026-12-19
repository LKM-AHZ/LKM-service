import uuid
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import StreamingResponse

from app.common import (
    ApiResp,
    ModuleStatus,
    PageData,
    PaginateDep,
    PaginateParams,
)
from app.contracts import CurrentUser
from app.db.session import get_read_session, get_session
from app.err import respond
from app.modules.qa.images import serve_question_image, upload_question_image
from app.modules.qa.schemas import (
    AcceptIn,
    AnswerCreate,
    AnswerOut,
    CloseIn,
    QuestionCreate,
    QuestionDetail,
    QuestionOut,
)
from app.modules.qa.service import (
    accept_answer,
    close_question,
    create_answer,
    create_question,
    get_question,
    list_questions,
)
from app.ports.authz import RequireLevel


def _status() -> ModuleStatus:
    return ModuleStatus(
        module="qa",
        status="implemented",
        responsibility="求助/问答：悬赏问答，发问锁定 escrow、采纳派发、撤单退回。",
        next_steps=[
            "回答点赞/认可、搜索/标签、通知",
            "跨账号同设备刷分识别",
        ],
    )


router = APIRouter(prefix="/content/qa", tags=["qa"])


@router.get("/status", response_model=ModuleStatus)
async def qa_status() -> ModuleStatus:
    return _status()


@router.get("/questions", response_model=ApiResp[PageData[QuestionOut]])
@respond
async def qa_list(
    category: Literal["help", "volunteer"] | None = Query(default=None),
    sort: Literal["newest", "bounty"] = Query(default="newest"),
    author_id: uuid.UUID | None = Query(default=None),
    board_id: uuid.UUID | None = Query(default=None),
    pag: PaginateParams = Depends(PaginateDep()),
    db: AsyncSession = Depends(get_read_session),
) -> PageData[QuestionOut]:
    return await list_questions(
        db,
        page=pag.page,
        limit=pag.limit,
        category=category,
        sort=sort,
        author_id=author_id,
        board_id=board_id,
    )


@router.get("/questions/{question_id}", response_model=ApiResp[QuestionDetail])
@respond
async def qa_detail(
    question_id: uuid.UUID, db: AsyncSession = Depends(get_read_session)
) -> QuestionDetail:
    return await get_question(db, question_id)


@router.post("/questions", response_model=ApiResp[QuestionOut])
@respond
async def qa_ask(
    info: QuestionCreate,
    cur: CurrentUser = RequireLevel("normal"),
    db: AsyncSession = Depends(get_session),
) -> QuestionOut:
    return await create_question(db, cur.id, info)


@router.post("/questions/{question_id}/answers", response_model=ApiResp[AnswerOut])
@respond
async def qa_answer(
    question_id: uuid.UUID,
    info: AnswerCreate,
    cur: CurrentUser = RequireLevel("normal"),
    db: AsyncSession = Depends(get_session),
) -> AnswerOut:
    return await create_answer(db, question_id, cur.id, info)


@router.post("/questions/{question_id}/images", response_model=ApiResp[dict[str, str]])
@respond
async def qa_upload_image(
    question_id: uuid.UUID,
    file: UploadFile = File(...),
    image_id: uuid.UUID = Form(...),
    cur: CurrentUser = RequireLevel("normal"),
    db: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    return {"url": await upload_question_image(db, question_id, cur.id, image_id, file)}


@router.get("/questions/{question_id}/images/{image_id}")
async def qa_image(
    question_id: uuid.UUID,
    image_id: uuid.UUID,
    db: AsyncSession = Depends(get_read_session),
) -> StreamingResponse:
    return await serve_question_image(db, question_id, image_id)


@router.post("/questions/{question_id}/accept", response_model=ApiResp[AnswerOut])
@respond
async def qa_accept(
    question_id: uuid.UUID,
    body: AcceptIn,
    # 与 qa_ask/qa_answer 同级：采纳/关闭会动 escrow 派发与退款，被降级用户不应再操作
    cur: CurrentUser = RequireLevel("normal"),
    db: AsyncSession = Depends(get_session),
) -> AnswerOut:
    return await accept_answer(db, question_id, body.answer_id, cur.id)


@router.post("/questions/{question_id}/close", response_model=ApiResp[QuestionOut])
@respond
async def qa_close(
    question_id: uuid.UUID,
    body: CloseIn | None = None,
    cur: CurrentUser = RequireLevel("normal"),
    db: AsyncSession = Depends(get_session),
) -> QuestionOut:
    # body 保持可选（不带 body 直接关单是既有用法），有 body 时字段类型由 schema 校验
    acc_id = body.accepted_answer_id if body is not None else None
    return await close_question(
        db, question_id, cur.id, accepted_answer_id=acc_id or None
    )
