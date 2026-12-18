"""成就真值读口，由 composition root 聚合各业务域。"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.ports.registry import get


async def counts(db: AsyncSession, user_id: uuid.UUID) -> dict[str, int]:
    return await get("contribution_reader").counts(db, user_id)
