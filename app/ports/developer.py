"""业务应用公开资料解析端口，属主域校验项目与发布者管理权限。"""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ports.registry import get


async def resolve(
    db: AsyncSession,
    *,
    actor_id: uuid.UUID | None,
    project_id: uuid.UUID | None,
    publisher_id: uuid.UUID | None,
    picture_id: uuid.UUID | None,
    background_id: uuid.UUID | None,
) -> dict[str, Any]:
    return await get("developer_metadata").resolve(
        db,
        actor_id=actor_id,
        project_id=project_id,
        publisher_id=publisher_id,
        picture_id=picture_id,
        background_id=background_id,
    )
