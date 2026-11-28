"""扫码 / 设备码登录（Solar QR 登录兼容面，裸 JSON）。

流程：新设备 ``POST /auth/qr`` 建会话并轮询 ``GET /auth/qr/{id}``；已登录设备
``POST /auth/qr/{id}/scan`` + ``/approve``，批准时调用统一的
:func:`auth.service_auth.issue_session_tokens` 签发令牌并暂存在会话行；新设备下次
轮询一次性取走（``consumed_at`` 置位后清空）。

设备码（``/device-code/{code}``）复用同一张表，只是用 ``user_code`` 代替二维码。
"""

from __future__ import annotations

import datetime
import hashlib
import secrets
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.db.session import get_auth_session
from auth.deps import get_current_user, require_device_id
from auth.models import AuthQrSession, User
from auth.schemas import QrCreate
from auth.service_auth import issue_session_tokens
from core.contracts import CurrentUser
from core.err import BizError, CommonErr

router = APIRouter(prefix="/auth/qr", tags=["auth-qr"])

_TTL = datetime.timedelta(minutes=5)


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _device_hash(device: str, request: Request) -> str:
    raw = f"{device}:{request.headers.get('user-agent', '')}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _uuid_or_404(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise BizError(CommonErr.NOT_FOUND, "qr login not found") from None


def _wire(row: AuthQrSession) -> dict[str, Any]:
    return {
        "qr_challenge_id": str(row.id),
        # 桌面审批页会拿它去 `/auth/challenge/{id}` 读 scopes；QR 流程没有独立
        # challenge，回同一 id，让前端读取失败时按「无 scopes」降级。
        "auth_challenge_id": str(row.id),
        "user_code": row.user_code,
        "status": row.status,
        "expires_at": row.expires_at.isoformat(),
        "device_name": row.device_name,
        "platform": row.platform,
    }


async def _expire_if_stale(db: AsyncSession, row: AuthQrSession) -> None:
    if row.status in {"pending", "scanned"} and row.expires_at <= _now():
        row.status = "expired"
        await db.flush()


def _consume_token(row: AuthQrSession) -> dict[str, Any]:
    data = _wire(row)
    if row.status == "approved" and row.consumed_at is None and row.token_json:
        data["access_token"] = row.token_json.get("access_token")
        data["refresh_token"] = row.token_json.get("refresh_token")
        row.consumed_at = _now()
        row.token_json = None
    return data


async def _get_row(db: AsyncSession, qr_id: str) -> AuthQrSession:
    row = await db.get(AuthQrSession, _uuid_or_404(qr_id))
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "qr login not found")
    return row


async def _get_by_code(db: AsyncSession, code: str) -> AuthQrSession:
    row = await db.scalar(
        select(AuthQrSession).where(
            AuthQrSession.user_code == code.strip().upper()
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "device code not found")
    return row


async def _approve(
    db: AsyncSession, row: AuthQrSession, cur: CurrentUser
) -> None:
    await _expire_if_stale(db, row)
    if row.status in {"approved", "declined", "expired"}:
        raise BizError(CommonErr.INVALID_INPUT, "qr login is closed")
    user = await db.get(User, cur.id)
    if user is None:
        raise BizError(CommonErr.UNAUTHORIZED, "user not found")
    access, refresh = await issue_session_tokens(db, user)
    row.token_json = {"access_token": access, "refresh_token": refresh}
    row.user_id = cur.id
    row.status = "approved"
    row.approved_at = _now()
    await db.flush()


async def _decline(db: AsyncSession, row: AuthQrSession) -> None:
    await _expire_if_stale(db, row)
    if row.status in {"approved", "declined", "expired"}:
        raise BizError(CommonErr.INVALID_INPUT, "qr login is closed")
    row.status = "declined"
    await db.flush()


# ── 二维码流程 ────────────────────────────────────────────────────────
@router.post("")
async def create_qr(
    payload: QrCreate,
    request: Request,
    device: str = Depends(require_device_id),
    db: AsyncSession = Depends(get_auth_session),
) -> dict[str, Any]:
    row = AuthQrSession(
        device_hash=_device_hash(device, request),
        device_name=payload.device_name[:128],
        platform=payload.platform,
        user_code=secrets.token_hex(4).upper(),
        expires_at=_now() + _TTL,
    )
    db.add(row)
    await db.flush()
    return _wire(row)


@router.get("/{qr_id}")
async def get_qr(
    qr_id: str, db: AsyncSession = Depends(get_auth_session)
) -> dict[str, Any]:
    row = await _get_row(db, qr_id)
    await _expire_if_stale(db, row)
    data = _consume_token(row)
    await db.flush()
    return data


@router.get("/{qr_id}/status")
async def get_qr_status(
    qr_id: str, db: AsyncSession = Depends(get_auth_session)
) -> dict[str, Any]:
    """审批设备轮询用：只回状态，不取走新设备的令牌。

    ``GET /auth/qr/{id}`` 在 approved 后会一次性交付 token 并置 ``consumed_at``；
    审批端若用同一个端点轮询，会把本该属于新设备的令牌抢走。
    """
    row = await _get_row(db, qr_id)
    await _expire_if_stale(db, row)
    await db.flush()
    return _wire(row)


@router.post("/{qr_id}/scan")
async def scan_qr(
    qr_id: str,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> dict[str, Any]:
    row = await _get_row(db, qr_id)
    await _expire_if_stale(db, row)
    if row.status == "pending":
        row.status = "scanned"
        await db.flush()
    return {"ok": True, "status": row.status}


@router.post("/{qr_id}/approve")
async def approve_qr(
    qr_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> dict[str, Any]:
    await _approve(db, await _get_row(db, qr_id), cur)
    return {"ok": True}


@router.post("/{qr_id}/decline")
async def decline_qr(
    qr_id: str,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> dict[str, Any]:
    await _decline(db, await _get_row(db, qr_id))
    return {"ok": True}


# ── 设备码流程（同一张表，用 user_code 检索）────────────────────────────
@router.get("/device-code/{code}")
async def get_device_code(
    code: str, db: AsyncSession = Depends(get_auth_session)
) -> dict[str, Any]:
    row = await _get_by_code(db, code)
    await _expire_if_stale(db, row)
    data = _consume_token(row)
    await db.flush()
    return data


@router.get("/device-code/{code}/status")
async def get_device_code_status(
    code: str, db: AsyncSession = Depends(get_auth_session)
) -> dict[str, Any]:
    """设备码审批端轮询用（不交付令牌，理由同 ``/{qr_id}/status``）。"""
    row = await _get_by_code(db, code)
    await _expire_if_stale(db, row)
    await db.flush()
    return _wire(row)


@router.post("/device-code/{code}/approve")
async def approve_device_code(
    code: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> dict[str, Any]:
    await _approve(db, await _get_by_code(db, code), cur)
    return {"ok": True}


@router.post("/device-code/{code}/decline")
async def decline_device_code(
    code: str,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> dict[str, Any]:
    await _decline(db, await _get_by_code(db, code))
    return {"ok": True}
