"""设备心跳、当前状态与历史状态的公共读面。"""

import datetime
import uuid
from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import CurrentUser
from app.db.base import now_iso
from app.db.session import get_session
from app.modules.accounts.models import (
    AccountPresence,
    AccountStatus,
    AccountStatusHistory,
)
from app.ports import files
from app.ports.authz import get_current_user
from app.ws.manager import manager

router = APIRouter(tags=["account-presence"])


class HeartbeatIn(BaseModel):
    device_id: str = Field(min_length=1, max_length=128)
    device_name: str = Field(default="", max_length=200)
    device_label: str | None = Field(default=None, max_length=200)
    platform: int = Field(default=0, ge=0)
    is_idle: bool = False
    app_identifier: str | None = Field(default=None, max_length=200)


@router.post("/stargate/accounts/me/presence")
async def heartbeat(
    body: HeartbeatIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    now = now_iso()
    data = body.model_dump()
    existing = await db.get(
        AccountPresence, (cur.id, body.device_id), populate_existing=True
    )
    active = (
        existing.last_active_at
        if body.is_idle and existing and existing.expires_at > now
        else now
    )
    values = dict(
        user_id=cur.id,
        device_id=body.device_id,
        data=data,
        last_active_at=active,
        expires_at=now + datetime.timedelta(seconds=90),
    )
    await db.execute(
        insert(AccountPresence)
        .values(**values)
        .on_conflict_do_update(index_elements=["user_id", "device_id"], set_=values)
    )
    return {"expires_at": values["expires_at"]}


async def archive_status(db: AsyncSession, user_id: uuid.UUID) -> None:
    now = now_iso()
    await db.execute(
        update(AccountStatusHistory)
        .where(
            AccountStatusHistory.user_id == user_id,
            or_(
                AccountStatusHistory.ended_at.is_(None),
                AccountStatusHistory.ended_at > now,
            ),
        )
        .values(ended_at=now)
    )


async def status_wire(
    db: AsyncSession,
    row: AccountStatus,
    *,
    live: Sequence[AccountPresence] | None = None,
    online: bool | None = None,
    refs: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    from app.modules.accounts.service import _status_wire

    value = _status_wire(row)
    if refs is None:
        refs = await files.file_refs(
            db, [r for r in [row.icon_id, row.background_id] if r]
        )
    value["icon"] = refs.get(str(row.icon_id))
    value["background"] = refs.get(str(row.background_id))
    if live is None:
        live = (
            await db.scalars(
                select(AccountPresence)
                .where(
                    AccountPresence.user_id == row.user_id,
                    AccountPresence.expires_at > now_iso(),
                )
                .execution_options(populate_existing=True)
            )
        ).all()
    if online is None:
        online = bool(live) or row.user_id in await manager.are_online([row.user_id])
    invisible = row.type == 3  # SnAccountStatusType.invisible
    value["is_online"] = online and not invisible
    value["is_idle"] = (
        bool(live) and all(d.data.get("is_idle", False) for d in live) and not invisible
    )
    value["idle_since"] = (
        max(d.last_active_at for d in live) if value["is_idle"] else None
    )
    value["app_identifier"] = (
        next(
            (
                d.data.get("app_identifier")
                for d in live
                if d.data.get("app_identifier")
            ),
            None,
        )
        if not invisible
        else None
    )
    value["online_devices"] = (
        [
            {
                "id": f"{row.user_id}:{d.device_id}",
                "device_id": d.device_id,
                "device_name": d.data.get("device_name", ""),
                "device_label": d.data.get("device_label"),
                "platform": d.data.get("platform", 0),
                "last_granted_at": d.last_active_at,
            }
            for d in live
        ]
        if not invisible
        else []
    )
    return value


async def status_history(
    db: AsyncSession,
    user_id: uuid.UUID,
    start: datetime.datetime,
    end: datetime.datetime,
) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(AccountStatusHistory)
            .where(
                AccountStatusHistory.user_id == user_id,
                AccountStatusHistory.started_at < end,
                or_(
                    AccountStatusHistory.ended_at.is_(None),
                    AccountStatusHistory.ended_at >= start,
                ),
            )
            .order_by(AccountStatusHistory.started_at)
        )
    ).all()
    ids = {
        data["id"]
        for row in rows
        for key in ["icon", "background"]
        if (data := row.data.get(key)) and data.get("id")
    }
    refs = await files.file_refs(db, ids)
    return [
        {
            **row.data,
            "created_at": row.started_at,
            "cleared_at": row.ended_at,
            **{
                key: refs.get(str(row.data[key]["id"])) if row.data.get(key) else None
                for key in ["icon", "background"]
            },
        }
        for row in rows
    ]


async def current_statuses(
    db: AsyncSession, ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[str, Any]]:
    now = now_iso()
    custom = {
        r.user_id: r
        for r in (
            await db.scalars(
                select(AccountStatus).where(
                    AccountStatus.user_id.in_(ids),
                    or_(
                        AccountStatus.cleared_at.is_(None),
                        AccountStatus.cleared_at > now,
                    ),
                )
            )
        ).all()
    }
    if not ids:
        return {}
    live: dict[uuid.UUID, list[AccountPresence]] = {}
    for device in (
        await db.scalars(
            select(AccountPresence)
            .where(AccountPresence.user_id.in_(ids), AccountPresence.expires_at > now)
            .execution_options(populate_existing=True)
        )
    ).all():
        live.setdefault(device.user_id, []).append(device)
    online = await manager.are_online(ids)
    assets = {
        asset
        for row in custom.values()
        for asset in [row.icon_id, row.background_id]
        if asset
    }
    refs = await files.file_refs(db, assets)
    result = {}
    for uid in ids:
        row = custom.get(uid)
        if row is None:
            # Ephemeral default contains identity only; presence remains authoritative.
            row = AccountStatus(
                id=uid,
                user_id=uid,
                attitude=0,
                type=0,
                label="",
                symbol=None,
                icon_id=None,
                background_id=None,
                meta=None,
                cleared_at=None,
                created_at=now,
                updated_at=now,
            )
        value = await status_wire(
            db,
            row,
            live=live.get(uid, []),
            online=bool(live.get(uid)) or uid in online,
            refs=refs,
        )
        value["is_customized"] = uid in custom
        result[uid] = value
    return result
