"""desktop 账户读面的 Stargate 兼容 REST（``/stargate/accounts/*``）。

桌面 ``UserInfoNotifier`` 把响应直接解析成 ``SnAccount``，故这里**不走 ApiResp 信封**，
与 ``friends_router`` 同款裸 JSON。资料字段经快照缝读，不直读 auth 表。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import CurrentUser
from app.db.session import get_read_session
from app.err import BizError, CommonErr
from app.ports import points as points_port
from app.ports.authz import get_current_user
from app.ports.snapshot import get_user_snapshot, get_user_snapshot_by_username

router = APIRouter(prefix="/stargate/accounts", tags=["stargate-accounts"])


@router.get("/me")
async def get_my_account(
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    from app.ports.accounts import account_profiles

    return (await account_profiles(db, [cur.id], str(request.base_url)))[cur.id]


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
    from app.ports.accounts import account_profiles

    return (await account_profiles(db, [user_id], str(request.base_url)))[user_id]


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
    from app.ports.accounts import account_profiles

    return (await account_profiles(db, [snapshot.user_id], str(request.base_url)))[
        snapshot.user_id
    ]
