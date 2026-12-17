"""AUTH 只读内部缝：校验应用关联的真实项目、发布者和公开图片。"""

import secrets
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.session import get_read_session
from app.err import BizError, CommonErr
from app.ports import developer
from app.secrets import reveal

router = APIRouter(tags=["develop-internal"])


class MetadataIn(BaseModel):
    actor_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    publisher_id: uuid.UUID | None = None
    picture_id: uuid.UUID | None = None
    background_id: uuid.UUID | None = None


async def require_auth_service(authorization: str = Header(default="")) -> None:
    token = reveal(settings.auth_http_token)
    scheme, _, supplied = authorization.partition(" ")
    if (
        not token
        or scheme.lower() != "bearer"
        or not secrets.compare_digest(token.encode(), supplied.encode())
    ):
        raise BizError(CommonErr.UNAUTHORIZED)


@router.post(
    "/develop/internal/app-metadata", dependencies=[Depends(require_auth_service)]
)
async def metadata(
    body: MetadataIn, db: AsyncSession = Depends(get_read_session)
) -> dict[str, Any]:
    return await developer.resolve(db, **body.model_dump())
