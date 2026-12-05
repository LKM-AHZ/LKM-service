"""desktop 账户读面的 Stargate 兼容 REST（``/stargate/accounts/*``）。

桌面 ``UserInfoNotifier`` 把响应直接解析成 ``SnAccount``，故这里**不走 ApiResp 信封**，
与 ``friends_router`` 同款裸 JSON。资料字段经快照缝读，不直读 auth 表。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.accounts import badge_rows, credit_balance, credit_level
from core.contracts import CurrentUser, UserSnapshot
from core.db.session import get_read_session
from core.err import BizError, CommonErr
from core.ports import points as points_port
from core.ports.authz import get_current_user
from core.ports.snapshot import get_user_snapshot, get_user_snapshot_by_username

router = APIRouter(prefix="/stargate/accounts", tags=["stargate-accounts"])


def _picture(snapshot: UserSnapshot | None, user_id: uuid.UUID, base_url: str) -> dict[str, Any] | None:
    if snapshot is None or not snapshot.avatar:
        return None
    return {
        "id": snapshot.avatar,
        "name": "avatar",
        "mime_type": "image/*",
        "url": f"{base_url}api/v1/auth/avatar/{user_id}?v={snapshot.avatar}",
    }


def _account_payload(
    snapshot: UserSnapshot | None,
    user_id: uuid.UUID,
    *,
    base_url: str,
    timestamp: datetime.datetime,
    experience: int = 0,
    level: int = 1,
    leveling_progress: float = 0.0,
    badges: list[dict[str, Any]] | None = None,
    social_credits: float = 100.0,
) -> dict[str, Any]:
    """``SnAccount`` 的最小兼容形状（必填字段齐全，其余走 SDK 默认值）。

    ``experience/level/leveling_progress`` 来自积分域成长体系（累计获得口径）。
    """
    name = snapshot.username if snapshot is not None else str(user_id)
    nick = name
    if snapshot is not None:
        nick = snapshot.nickname or snapshot.display_name or name
    picture = _picture(snapshot, user_id, base_url)
    profile = {
        "id": str(user_id),
        "bio": snapshot.bio if snapshot is not None else "",
        "picture": picture,
        "background": None,
        "verification": None,
        "active_badge": snapshot.active_badge if snapshot is not None else None,
        "username_color": None,
        "links": [],
        "experience": experience,
        "level": level,
        "social_credits": social_credits,
        "social_credits_level": credit_level(social_credits),
        "leveling_progress": leveling_progress,
        "created_at": timestamp,
        "updated_at": timestamp,
        "deleted_at": None,
    }
    return {
        "id": str(user_id),
        "name": name,
        "nick": nick,
        "language": "zh_CN",
        "region": "",
        "is_superuser": snapshot is not None and snapshot.role == "admin",
        "automated_id": None,
        "profile": profile,
        "perk_subscription": None,
        "badges": badges or [],
        "contacts": [],
        "activated_at": snapshot.activated_at if snapshot is not None else None,
        "created_at": timestamp,
        "updated_at": timestamp,
        "deleted_at": None,
    }


@router.get("/me")
async def get_my_account(
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    snapshot = await get_user_snapshot(db, user_id=cur.id)
    experience, level, progress = await points_port.experience_progress(
        db, user_id=cur.id
    )
    return _account_payload(
        snapshot,
        cur.id,
        base_url=str(request.base_url),
        timestamp=datetime.datetime.now(datetime.UTC),
        experience=experience,
        level=level,
        leveling_progress=progress,
        badges=badge_rows(cur.id, level),
        social_credits=await credit_balance(db, cur.id),
    )


@router.get("/me/leveling")
async def list_my_leveling(
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    """经验历史（入账正数流水），裸数组 + ``X-Total``（desktop ``SnExperienceRecord``）。"""
    rows, total = await points_port.earned_ledger_page(
        db, user_id=cur.id, offset=offset, limit=take
    )
    response.headers["X-Total"] = str(total)
    return [
        {
            "id": row["id"],
            "delta": row["delta"],
            "reason_type": row["ref_type"],
            "reason": row["reason"],
            "bonus_multiplier": 1.0,
            "created_at": row["created_at"],
            "updated_at": row["created_at"],
            "deleted_at": None,
        }
        for row in rows
    ]


@router.get("/id/{user_id}")
async def get_account_by_id(
    user_id: uuid.UUID,
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    """``SnAccount`` by uuid（桌面 ``accounts.getAccountById`` 的路径）。"""
    snapshot = await get_user_snapshot(db, user_id=user_id)
    if snapshot is None:
        raise BizError(CommonErr.NOT_FOUND, "account not found")
    experience, level, progress = await points_port.experience_progress(
        db, user_id=user_id
    )
    return _account_payload(
        snapshot,
        user_id,
        base_url=str(request.base_url),
        timestamp=datetime.datetime.now(datetime.UTC),
        experience=experience,
        level=level,
        leveling_progress=progress,
        badges=badge_rows(user_id, level),
        social_credits=await credit_balance(db, user_id),
    )


@router.get("/{username}")
async def get_account_by_username(
    username: str,
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    snapshot = await get_user_snapshot_by_username(db, username=username)
    if snapshot is None:
        raise BizError(CommonErr.NOT_FOUND, "account not found")
    experience, level, progress = await points_port.experience_progress(
        db, user_id=snapshot.user_id
    )
    return _account_payload(
        snapshot,
        snapshot.user_id,
        base_url=str(request.base_url),
        timestamp=datetime.datetime.now(datetime.UTC),
        experience=experience,
        level=level,
        leveling_progress=progress,
        badges=badge_rows(snapshot.user_id, level),
        social_credits=await credit_balance(db, snapshot.user_id),
    )
