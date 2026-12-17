"""数据库驱动的启动素材配置与公开清单。"""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, Field, HttpUrl, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import CurrentUser
from app.db.base import now_iso
from app.db.session import get_read_session, get_session
from app.err import BizError, CommonErr
from app.modules.accounts.models import LandingAsset
from app.ports.authz import RequireLevel

router = APIRouter()


class LandingAssetIn(BaseModel):
    url: HttpUrl
    orientation: Literal["portrait", "landscape"] = "portrait"
    background_color_value: int | None = Field(default=None, ge=0, le=0xFFFFFFFF)
    is_limited_time: bool = False
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None
    enabled: bool = True
    position: int = 0

    @model_validator(mode="after")
    def valid_period(self) -> "LandingAssetIn":
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValueError("ends_at must follow starts_at")
        return self


async def manifest(db: AsyncSession, *, admin: bool = False) -> dict:
    rows = (
        await db.scalars(
            select(LandingAsset).order_by(LandingAsset.position, LandingAsset.id)
        )
    ).all()
    now = now_iso()
    assets = []
    for row in rows:
        value = LandingAssetIn.model_validate(
            {**row.data, "enabled": row.enabled, "position": row.position}
        )
        if not admin and (
            not row.enabled
            or (value.starts_at and now < value.starts_at)
            or (value.ends_at and now >= value.ends_at)
        ):
            continue
        data = value.model_dump(mode="json")
        if not admin:
            data.pop("enabled")
            data.pop("position")
        assets.append({"id": str(row.id), **data})
    return {"assets": assets}


@router.get("/stargate/admin/landing")
async def list_assets(
    _cur: CurrentUser = RequireLevel("admin"),
    db: AsyncSession = Depends(get_read_session),
) -> dict:
    return await manifest(db, admin=True)


@router.put("/stargate/admin/landing/{asset_id}")
async def put_asset(
    asset_id: uuid.UUID,
    payload: LandingAssetIn,
    _cur: CurrentUser = RequireLevel("admin"),
    db: AsyncSession = Depends(get_session),
) -> dict:
    row = await db.get(LandingAsset, asset_id)
    if row is None:
        row = LandingAsset(id=asset_id)
        db.add(row)
    row.data = payload.model_dump(mode="json")
    row.enabled, row.position = payload.enabled, payload.position
    await db.flush()
    return {"id": str(row.id), **row.data}


@router.delete("/stargate/admin/landing/{asset_id}")
async def delete_asset(
    asset_id: uuid.UUID,
    _cur: CurrentUser = RequireLevel("admin"),
    db: AsyncSession = Depends(get_session),
) -> dict:
    row = await db.get(LandingAsset, asset_id)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND)
    await db.delete(row)
    await db.flush()
    return {}
