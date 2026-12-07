"""Onboarding 路由 —— 注册后四步引导向导的分步持久化。

所有端点都需要已登录用户（get_current_user）。

GET  /auth/onboarding                  -> 当前引导进度（未开始返回默认 step=1）
PUT  /auth/onboarding/steps/{step}     {data} -> 合并某一步分步数据
POST /auth/onboarding/skip             -> 整体跳过并视为完成
"""

import json

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from auth.db.session import get_auth_session
from auth.deps import CurrentUser, get_current_user
from auth.schemas import OnboardingState, OnboardingStepRequest
from auth.service_onboarding import (
    get_onboarding_state,
    mark_onboarding_skipped,
    set_onboarding_step,
)
from core.common import ApiResp
from core.config import settings
from core.err import BizError, CommonErr, respond

router = APIRouter(prefix="/auth/onboarding", tags=["auth"])

ONBOARDING_STEPS = (1, 2, 3, 4)

# 单步 data 的防御性上限（序列化字节）：四步向导的问答远小于此，仅防无界膨胀
_DATA_MAX_BYTES = settings.onboarding_data_max_bytes


@router.get("", response_model=ApiResp[OnboardingState])
@respond
async def get_onboarding(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> OnboardingState:
    """读取当前用户引导进度；未开始时返回默认 step=1，不 404。"""
    return await get_onboarding_state(db, cur.id)


@router.put("/steps/{step}", response_model=ApiResp[OnboardingState])
@respond
async def put_onboarding_step(
    step: int,
    body: OnboardingStepRequest,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> OnboardingState:
    """合并某一步的分步数据并记录当前 step（可回退/跳步：不强制前进序）。

    ``data`` 是任意 JSON 且直接并入行内 JSON 列，故在此设一个防御性上限：
    否则单个已登录用户可写入无界/深度嵌套的 JSON，撑大单行。真正的解法是收窄成
    有界 schema，当前先按序列化长度兜底。
    """
    if step not in ONBOARDING_STEPS:
        raise BizError(CommonErr.INVALID_INPUT, "Step out of range")
    if len(json.dumps(body.data, ensure_ascii=False)) > _DATA_MAX_BYTES:
        raise BizError(CommonErr.INVALID_INPUT, "Onboarding data too large")
    return await set_onboarding_step(db, cur.id, step, body.data)


@router.post("/skip", response_model=ApiResp[OnboardingState])
@respond
async def skip_onboarding(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> OnboardingState:
    """整体跳过引导并视为完成。"""
    return await mark_onboarding_skipped(db, cur.id)
