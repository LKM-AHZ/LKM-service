"""Admin 端点：relay 发布失败归档（``event_failures``）的列表 / 重放。

与 ``dlq_router`` 同形但**故障域不同**：DLQ（``dlq_messages``）管**消费侧**失败，本表管
**relay 发布侧**投不出的归档（见 ``app/db/event_failure.py`` 模块 docstring）。

蓝图 §5.1 第 3 条要求该表「驱动人工/脚本修复后重放」——此前只有只读分析入口
（ClickHouse ``lkm.event_failures`` 数据集），运维定位并修好根因后**没有可执行的重放手段**，
归档副本只能躺在表里。本路由补上这条通道。

响应统一走 ``@respond`` 包络（``{code, data, message, request_id}``），与其余 admin 端点一致。
读取需要 ``admin.events_manage``；重放还需要后台 2FA 信任。
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bus import contracts as bus_contracts
from app.common import ApiResp, ListData
from app.config import settings
from app.contracts import CurrentUser
from app.db.event_failure import EventFailure, replay_failure
from app.db.session import get_read_session, get_session
from app.err import BizError, CommonErr, respond
from app.modules.admin.deps import require_admin, require_admin_2fa
from app.modules.admin.permissions import require_permission
from app.modules.rbac.permissions import Permission

router = APIRouter(prefix="/admin/event-failures", tags=["admin-event-failures"])


class _EventFailureItem(BaseModel):
    """归档失败列表项（就地私有 schema，避免依赖业务 admin schemas）。"""

    id: uuid.UUID
    event_id: str
    routing_key: str
    attempt_count: int
    reason: str
    folded_at: str | None = None
    replayed_at: str | None = None
    payload: Any = None


class _ReplayBody(BaseModel):
    routing_key: str | None = None
    payload: dict[str, Any] | None = None


@router.get("", response_model=ApiResp[ListData[_EventFailureItem]])
@respond
async def list_event_failures(
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    db: AsyncSession = Depends(get_read_session),
    cur: CurrentUser = require_admin,
) -> ListData[_EventFailureItem]:
    await require_permission(db, cur, Permission.admin_events_manage)
    rows = (
        (
            await db.execute(
                select(EventFailure)
                .order_by(EventFailure.folded_at.desc(), EventFailure.id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return ListData(
        items=[
            _EventFailureItem(
                id=r.id,
                event_id=r.event_id,
                routing_key=r.routing_key,
                attempt_count=r.attempt_count,
                reason=r.reason,
                folded_at=r.folded_at.isoformat() if r.folded_at else None,
                replayed_at=r.replayed_at.isoformat() if r.replayed_at else None,
                payload=r.payload_json,
            )
            for r in rows
        ]
    )


@router.post("/{failure_id}/replay", response_model=ApiResp[dict[str, Any]])
@respond
async def replay_event_failure(
    failure_id: uuid.UUID,
    body: _ReplayBody | None = None,
    db: AsyncSession = Depends(get_session),
    cur: CurrentUser = require_admin_2fa,
) -> dict[str, Any]:
    await require_permission(db, cur, Permission.admin_events_manage)
    ok = await replay_failure(
        db,
        failure_id,
        routing_key=body.routing_key if body else None,
        payload=body.payload if body else None,
    )
    if not ok:
        await db.rollback()
        row = await db.scalar(select(EventFailure).where(EventFailure.id == failure_id))
        if row is None:
            raise BizError(CommonErr.NOT_FOUND, "归档失败事件不存在")
        if row.replayed_at is not None:
            raise BizError(CommonErr.CONFLICT, "该失败事件已重放")
        if not settings.message_bus_enabled:
            raise BizError(CommonErr.UNAVAILABLE, "重放失败：消息总线未启用")
        rk = (
            row.routing_key
            if body is None or body.routing_key is None
            else body.routing_key
        )
        payload = (
            row.payload_json if body is None or body.payload is None else body.payload
        )
        reason = bus_contracts.permanent_failure_reason(
            rk, {**payload, "event_id": row.event_id}
        )
        if reason:
            raise BizError(CommonErr.INVALID_INPUT, f"重放事件仍无效：{reason}")
        raise BizError(CommonErr.CONFLICT, "该事件已在投递或重放状态已变化")
    return {"ok": True}
