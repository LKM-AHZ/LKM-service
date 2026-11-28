"""桌面开发者面：应用公开资料与 App Connect 签名校验。

``/develop/apps/{slug}`` 的 JSON 刻意拼成桌面 ``WebAuthAppInfo.fromJson`` 能吃的完整形状
（客户端表没有项目/发布者实体，就用空 publisher 占位）；Consent UI 对缺省字段本来就有回落。
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from auth import service_open
from auth.db.session import get_auth_session
from auth.deps import get_current_user
from core.contracts import CurrentUser
from core.err import BizError, CommonErr

router = APIRouter(prefix="/develop", tags=["develop"])


def app_info(client: Any) -> dict[str, Any]:
    """桌面 ``WebAuthAppInfo``/``SnDevProject`` 的完整 snake_case 形状。"""
    stamp = client.created_at.isoformat()
    updated = client.updated_at.isoformat()
    identity = str(client.id)
    project = {
        "id": identity,
        "slug": client.client_id,
        "name": client.name,
        "description": client.description or "",
        "developer": {"id": identity, "publisher_id": "", "publisher": None},
        "developer_id": "",
        "created_at": stamp,
        "updated_at": updated,
        "deleted_at": None,
    }
    return {
        "id": identity,
        "slug": client.client_id,
        "name": client.name,
        "description": client.description or "",
        "status": 0,
        "picture": None,
        "background": None,
        "verification": None,
        "links": {},
        "project_id": identity,
        "project": project,
        "resource_identifier": client.website or "",
        "created_at": stamp,
        "updated_at": updated,
        "deleted_at": None,
    }


@router.get("/apps/{slug}")
async def get_app(
    slug: str, db: AsyncSession = Depends(get_auth_session)
) -> dict[str, Any]:
    """公开应用资料（授权页/Connect 同意面板的来源证据）。"""
    client = await service_open.get_client(db, slug)
    return app_info(client)


class ConnectValidateIn(BaseModel):
    challenge: str
    signature: str
    secret_id: str | None = None


@router.post("/connect/{client_id}/validate")
async def validate_connect(
    client_id: str,
    payload: ConnectValidateIn,
    _cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_auth_session),
) -> dict[str, Any]:
    """校验 Web App Connect 的 HMAC 签名（``HMAC-SHA256(secret, challenge)`` hex）。"""
    if payload.secret_id and payload.secret_id != client_id:
        raise BizError(CommonErr.INVALID_INPUT, "secret_id mismatch")
    client = await service_open.get_client(db, client_id)
    if not client.secret:
        raise BizError(CommonErr.INVALID_INPUT, "client is public")
    expected = hmac.new(
        client.secret.encode(), payload.challenge.encode(), hashlib.sha256
    ).hexdigest()
    valid = hmac.compare_digest(expected, payload.signature)
    return {"valid": valid, "secret_id": client.client_id if valid else None}
