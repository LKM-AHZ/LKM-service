"""Rbac 域剩下的对象级仓储：属主列读取。

Role-to-permission grants now live only in auth; this module keeps the
``ResourceRepository`` seam used by ``check_owner``.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select

from app.db.repository import DbSession


class ResourceRepository:
    """对象级属主查询的资源缝。

    不绑定具体 ``model``（由 ``check_owner`` 运行期传入），故**不继承**模型化 CRUD 基类：
    原先以 ``model = object`` 占位继承 ``AsyncRepository``，会让那批依赖 ``self.model`` 的
    方法（get/get_many/count/exists/create/update_where/pg_upsert/soft_delete_where…）
    静默对着 object 发查询、在 SQLAlchemy 深处以难懂的方式炸开，而不是在契约层面直接失败。
    本类只保留会话与真正被调用的属主列查询。
    """

    def __init__(self, db: DbSession) -> None:
        self.db = db

    async def get_owner_row(
        self, model: type[Any], obj_id: uuid.UUID, id_field: str
    ) -> tuple[Any] | None:
        """只读取属主列；无资源返回 None，并过滤软删。

        不能用 ``self.db.get()``：它绕过 AsyncRepository._active_conditions 的软删条件，
        已删除的资源仍会解析成功并通过 check_owner 的属主校验。
        """
        stmt = select(getattr(model, id_field)).where(model.id == obj_id)
        if hasattr(model, "deleted_at"):
            stmt = stmt.where(model.deleted_at.is_(None))
        row = (await self.db.execute(stmt)).first()
        return (row[0],) if row is not None else None
