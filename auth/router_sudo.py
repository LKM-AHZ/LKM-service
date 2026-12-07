"""SDK 形状的 step-up（sudo）面：``/stargate/auth/*``。

桌面共享提权组件（``solar_network_foundation`` 的 SudoPromptSheet）固定调用这些路径与
裸 JSON 形状；成功后只把**当前会话**（refresh token 行）标记 ``sudo_until``，不换令牌。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from auth import service_open
from auth.db.session import get_auth_session
from auth.deps import _parse_bearer, get_current_user, parse_access_claims
from auth.models import AuthChallenge, User
from auth.security import verifypwd
from auth.service_2fa import get_enabled_totp, verify_user_totp
from core.client_ip import client_ip
from core.config import settings
from core.contracts import CurrentUser
from core.db.base import now_iso
from core.err import BizError, CommonErr
from core.throttle import check_password_login_rate_limit

router = APIRouter(prefix="/stargate/auth", tags=["auth-sudo"])

_MAX_ATTEMPTS = settings.sudo_challenge_max_attempts


def _no_factors() -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content={
            "code": "AUTH_NO_AUTH_FACTORS",
            "message": "No factor can satisfy elevation",
            "data": None,
        },
    )


async def _load_sudo(
    db: AsyncSession, challenge_id: uuid.UUID, user_id: uuid.UUID
) -> AuthChallenge:
    challenge = await db.get(AuthChallenge, challenge_id)
    if (
        challenge is None
        or challenge.purpose != "sudo"
        or challenge.user_id != user_id
    ):
        raise BizError(CommonErr.NOT_FOUND, "sudo challenge not found")
    if challenge.consumed or challenge.status != "pending":
        raise BizError(CommonErr.INVALID_INPUT, "sudo challenge closed")
    if challenge.expires_at <= now_iso():
        raise BizError(CommonErr.INVALID_INPUT, "sudo challenge expired")
    return challenge


@router.post("/sudo")
async def start_sudo(
    cur: CurrentUser = Depends(get_current_user),
    token: str = Depends(_parse_bearer),
    db: AsyncSession = Depends(get_auth_session),
) -> Any:
    user = await db.get(User, cur.id)
    if user is None or not user.hashed_password:
        return _no_factors()
    _, payload, _ = parse_access_claims(token)
    challenge = await service_open.start_sudo_challenge(db, user, dict(payload))
    return service_open.sdk_challenge(challenge, step_remain=1)


@router.get("/challenge/{challenge_id}/factors")
async def list_sudo_factors(
    challenge_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> list[dict[str, Any]]:
    await _load_sudo(db, challenge_id, cur.id)
    totp = await get_enabled_totp(db, cur.id)
    return service_open.sudo_factors(totp is not None)


@router.post("/challenge/{challenge_id}/factors/{factor_id}")
async def send_sudo_code(
    challenge_id: uuid.UUID,
    factor_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> dict[str, Any]:
    del db
    # 密码与 TOTP 都在输入框里现填；没有可发送的电子验证码因子。
    if factor_id not in {"password", "totp"}:
        raise BizError(CommonErr.INVALID_INPUT, "unknown factor")
    return {}


class SudoSubmitIn(BaseModel):
    factor_id: str
    password: str | None = None


@router.patch("/challenge/{challenge_id}")
async def submit_sudo(
    challenge_id: uuid.UUID,
    payload: SudoSubmitIn,
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> Any:
    challenge = await _load_sudo(db, challenge_id, cur.id)
    user = await db.get(User, cur.id)
    if user is None:
        raise BizError(CommonErr.UNAUTHORIZED, "user not found")

    challenge.attempts += 1
    if challenge.attempts > _MAX_ATTEMPTS:
        challenge.status = "cancelled"
        challenge.consumed = True
        await db.flush()
        raise BizError(CommonErr.INVALID_INPUT, "too many attempts")

    credential = payload.password or ""
    try:
        if payload.factor_id == "password":
            await check_password_login_rate_limit(client_ip(request))
            if not await verifypwd(credential, user.hashed_password):
                raise BizError(CommonErr.UNAUTHORIZED, "invalid password")
        elif payload.factor_id == "totp":
            await verify_user_totp(db, user.id, credential)
        else:
            raise BizError(CommonErr.INVALID_INPUT, "unknown factor")
    except BizError:
        await db.flush()
        raise

    await service_open.mark_elevated(db, challenge)
    return service_open.sdk_challenge(challenge, step_remain=0)
