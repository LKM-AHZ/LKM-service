"""桌面 MLS 控制面兼容面（``/stargate/e2ee/mls/*``）。

密码学在客户端；这里只做 KeyPackage 一次性分发、群组元数据与按设备信封建箱。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import CurrentUser
from app.db.session import get_read_session, get_session
from app.modules.e2ee import service
from app.modules.e2ee.schemas import (
    BootstrapIn,
    CommitFanoutIn,
    GroupCommitIn,
    GroupInfoIn,
    GroupResetIn,
    KeyPackageIn,
    MessageFanoutIn,
    ReadyBatchIn,
    ReshareIn,
    WelcomeFanoutIn,
)
from app.ports.authz import get_current_user

router = APIRouter(prefix="/stargate/e2ee/mls", tags=["e2ee"])


@router.put("/devices/me/kps")
async def upload_key_package(
    payload: KeyPackageIn,
    _device: str | None = Header(default=None, alias="X-Device-Id"),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.upload_key_package(db, cur.id, payload)
    return {}


@router.get("/keys/{account_id}/devices")
async def device_key_packages(
    account_id: uuid.UUID,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    return await service.take_device_key_packages(db, account_id)


@router.post("/devices/{device_id}/revoke")
async def revoke_device(
    device_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.revoke_device(db, cur.id, device_id)
    return {}


@router.get("/kp/status")
async def key_package_status(
    device_id: str | None = Header(default=None, alias="X-Device-Id"),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return await service.key_package_status(db, cur.id, device_id)


@router.post("/users/ready/batch")
async def users_ready(
    payload: ReadyBatchIn,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return {"users": await service.users_ready(db, payload.account_ids)}


@router.get("/users/{account_id}/ready")
async def user_ready(
    account_id: uuid.UUID,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return await service.user_ready(db, account_id)


# ── 群组 ────────────────────────────────────────────────────────────────
@router.post("/groups/{group_id}/bootstrap")
async def bootstrap_group(
    group_id: str,
    payload: BootstrapIn,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.bootstrap_group(db, group_id, payload)


@router.post("/groups/{group_id}/commit")
async def commit_group(
    group_id: str,
    payload: GroupCommitIn,
    device_id: str | None = Header(default=None, alias="X-Device-Id"),
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.commit_group(db, group_id, payload, device_id)


@router.post("/groups/{group_id}/welcome/fanout")
async def welcome_fanout(
    group_id: str,
    payload: WelcomeFanoutIn,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.welcome_fanout(db, group_id, payload)
    return {}


@router.post("/groups/{group_id}/commit/fanout")
async def commit_fanout(
    group_id: str,
    payload: CommitFanoutIn,
    device_id: str | None = Header(default=None, alias="X-Device-Id"),
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.commit_fanout(db, group_id, payload, device_id)
    return {}


@router.put("/groups/{group_id}/groupinfo")
async def put_group_info(
    group_id: str,
    payload: GroupInfoIn,
    device_id: str | None = Header(default=None, alias="X-Device-Id"),
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.put_group_info(db, group_id, payload, device_id)
    return {}


@router.get("/groups/{group_id}/groupinfo")
async def get_group_info(
    group_id: str,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, Any]:
    return await service.get_group_info(db, group_id)


@router.post("/groups/{group_id}/reshare-required")
async def mark_reshare(
    group_id: str,
    payload: ReshareIn,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.mark_reshare(db, cur.id, group_id, payload)
    return {}


@router.get("/devices/me/reshare-required")
async def list_reshare(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    return await service.list_reshare(db, cur.id)


@router.post("/devices/me/reshare-required/{group_id}/complete")
async def complete_reshare(
    group_id: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.complete_reshare(db, cur.id, group_id)
    return {}


@router.post("/groups/{group_id}/reset")
async def reset_group(
    group_id: str,
    payload: GroupResetIn,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await service.reset_group(db, group_id, payload)
    return {}


# ── 信封 ────────────────────────────────────────────────────────────────
@router.get("/envelopes/pending")
async def pending_envelopes(
    device_id: str | None = Query(default=None, alias="deviceId"),
    header_device: str | None = Header(default=None, alias="X-Device-Id"),
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[dict[str, Any]]:
    device = header_device or device_id
    if not device:
        return []
    return await service.pending_envelopes(db, device, _cur.id)


@router.post("/envelopes/{envelope_id}/ack")
async def ack_envelope(
    envelope_id: uuid.UUID,
    device_id: str | None = Query(default=None, alias="deviceId"),
    header_device: str | None = Header(default=None, alias="X-Device-Id"),
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    device = header_device or device_id
    if device:
        await service.ack_envelope(db, envelope_id, device, _cur.id)
    return {}


@router.post("/messages/fanout")
async def message_fanout(
    payload: MessageFanoutIn,
    device_id: str = Header(alias="X-Device-Id", min_length=1, max_length=128),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await service.message_fanout(
        db, cur.id, device_id, payload.room_id, payload.payload.model_dump()
    )
