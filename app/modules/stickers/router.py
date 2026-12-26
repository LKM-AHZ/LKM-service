"""``/sphere/stickers`` 兼容 REST 面（裸 JSON，列表总数放 ``X-Total``）。

固定路径（``/me`` / ``/search`` / ``/by-prefix`` / ``/lookup``）必须先于
``/{pack_id}`` 注册；包内固定子路径（``content/order`` 等）同理先于
``content/{sticker_id}``。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import CurrentUser
from app.db.session import get_read_session, get_session
from app.err import BizError, CommonErr
from app.modules.organizations.service import get_organization
from app.modules.stickers import service
from app.modules.stickers.schemas import (
    BatchRenderingUpdate,
    OrderUpdate,
    PackCreate,
    PackUpdate,
    StickerCreate,
    StickerUpdate,
)
from app.ports.authz import get_current_user
from app.ports.snapshot import get_user_snapshot_by_username

router = APIRouter(prefix="/sphere/stickers", tags=["stickers"])


def _base_url(request: Request) -> str:
    return str(request.base_url)


def _uuid_or_404(value: str) -> uuid.UUID:
    parsed = service._parse_uuid(value)
    if parsed is None:
        raise BizError(CommonErr.NOT_FOUND, "贴纸包不存在")
    return parsed


# ── 固定路径 ──────────────────────────────────────────────────────────


@router.get("")
@router.get("/", include_in_schema=False)
async def list_packs(
    response: Response,
    request: Request,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    org: str | None = Query(default=None),
    author: str | None = Query(default=None),
    order: str | None = Query(default=None),
    query: str | None = Query(default=None),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    organization_id = (
        (await get_organization(db, org)).id if org else None
    )
    account_id = None
    if author:
        snapshot = await get_user_snapshot_by_username(db, username=author)
        if snapshot is None:
            raise BizError(CommonErr.NOT_FOUND, "用户不存在")
        account_id = snapshot.user_id
    rows, total = await service.list_packs(
        db,
        offset=offset,
        take=take,
        organization_id=organization_id,
        account_id=account_id,
        query=query,
        order=order,
    )
    response.headers["X-Total"] = str(total)
    return await service._serialize_packs(
        db, rows, _base_url(request), include_stickers=False
    )


@router.get("/me")
async def my_packs(
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    return await service.my_ownerships(
        db, account_id=cur.id, base_url=_base_url(request)
    )


@router.patch("/me/order")
async def reorder_my_packs(
    payload: OrderUpdate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    await service.reorder_owns(db, account_id=cur.id, payload=payload)


@router.get("/by-prefix/{prefix}")
async def pack_by_prefix(
    request: Request,
    prefix: str,
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return await service.pack_by_prefix(db, prefix, _base_url(request))


@router.get("/search")
async def search_stickers(
    query: str = Query(...),
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=10, ge=1, le=100),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    return await service.search(db, query=query, offset=offset, take=take)


@router.get("/lookup/{identifier}")
async def lookup_sticker(
    request: Request,
    identifier: str,
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return await service.lookup(db, identifier, _base_url(request))


@router.get("/lookup/{identifier}/open")
async def open_sticker(
    request: Request,
    identifier: str,
    db: AsyncSession = Depends(get_read_session),
) -> RedirectResponse:
    sticker = await service.lookup(db, identifier, _base_url(request))
    image_id = sticker["image"]["id"]
    return RedirectResponse(
        url=f"{_base_url(request)}api/v1/files/{image_id}/preview",
        status_code=302,
    )


@router.post("")
async def create_pack(
    request: Request,
    payload: PackCreate,
    org: str | None = Query(default=None),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.create_pack(
        db,
        account_id=cur.id,
        organization_name=org,
        payload=payload,
        base_url=_base_url(request),
    )


# ── 单个包 ────────────────────────────────────────────────────────────


@router.get("/{pack_id}")
async def get_pack(
    request: Request,
    pack_id: str,
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    pack = await service.get_pack(db, _uuid_or_404(pack_id))
    return await service.pack_detail(db, pack, _base_url(request))


@router.patch("/{pack_id}")
async def update_pack(
    request: Request,
    pack_id: str,
    payload: PackUpdate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    pack = await service.get_pack(db, _uuid_or_404(pack_id))
    return await service.update_pack(
        db,
        account_id=cur.id,
        pack=pack,
        payload=payload,
        base_url=_base_url(request),
    )


@router.delete("/{pack_id}")
async def delete_pack(
    pack_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    pack = await service.get_pack(db, _uuid_or_404(pack_id))
    await service.delete_pack(db, account_id=cur.id, pack=pack)


@router.get("/{pack_id}/content")
async def pack_content(
    pack_id: str,
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    pack = await service.get_pack(db, _uuid_or_404(pack_id))
    return await service.pack_content(db, pack)


@router.post("/{pack_id}/content")
async def create_sticker(
    pack_id: str,
    payload: StickerCreate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    pack = await service.get_pack(db, _uuid_or_404(pack_id))
    return await service.create_sticker(
        db, account_id=cur.id, pack=pack, payload=payload
    )


@router.patch("/{pack_id}/content/order")
async def reorder_stickers(
    pack_id: str,
    payload: OrderUpdate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    pack = await service.get_pack(db, _uuid_or_404(pack_id))
    await service.reorder_stickers(
        db, account_id=cur.id, pack=pack, payload=payload
    )


@router.patch("/{pack_id}/content/batch/rendering-settings")
async def batch_rendering(
    pack_id: str,
    payload: BatchRenderingUpdate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    pack = await service.get_pack(db, _uuid_or_404(pack_id))
    await service.batch_rendering(
        db, account_id=cur.id, pack=pack, payload=payload
    )


@router.get("/{pack_id}/content/{sticker_id}")
async def get_sticker(
    pack_id: str,
    sticker_id: str,
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    pack = await service.get_pack(db, _uuid_or_404(pack_id))
    sticker = await service.get_sticker(
        db, pack, _uuid_or_404(sticker_id)
    )
    return service._sticker_dict(sticker)


@router.patch("/{pack_id}/content/{sticker_id}")
async def update_sticker(
    pack_id: str,
    sticker_id: str,
    payload: StickerUpdate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    pack = await service.get_pack(db, _uuid_or_404(pack_id))
    sticker = await service.get_sticker(
        db, pack, _uuid_or_404(sticker_id)
    )
    return await service.update_sticker(
        db,
        account_id=cur.id,
        pack=pack,
        sticker=sticker,
        payload=payload,
    )


@router.delete("/{pack_id}/content/{sticker_id}")
async def delete_sticker(
    pack_id: str,
    sticker_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    pack = await service.get_pack(db, _uuid_or_404(pack_id))
    sticker = await service.get_sticker(
        db, pack, _uuid_or_404(sticker_id)
    )
    await service.delete_sticker(
        db, account_id=cur.id, pack=pack, sticker=sticker
    )


# ── 拥有权 ────────────────────────────────────────────────────────────


@router.get("/{pack_id}/own")
async def own_status(
    request: Request,
    pack_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    pack = await service.get_pack(db, _uuid_or_404(pack_id))
    await service.own_status(db, account_id=cur.id, pack=pack)
    return await service.acquire(
        db, account_id=cur.id, pack=pack, base_url=_base_url(request)
    )


@router.post("/{pack_id}/own")
async def acquire_pack(
    request: Request,
    pack_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    pack = await service.get_pack(db, _uuid_or_404(pack_id))
    return await service.acquire(
        db, account_id=cur.id, pack=pack, base_url=_base_url(request)
    )


@router.delete("/{pack_id}/own")
async def release_pack(
    pack_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> None:
    pack = await service.get_pack(db, _uuid_or_404(pack_id))
    await service.release(db, account_id=cur.id, pack=pack)
