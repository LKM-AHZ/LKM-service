"""RBAC 权限判定：权限点由 auth 的会话 verdict 下发。

判定失败按拒绝处理（fail-closed）：会话没有该权限点时返回 False，由调用方
（RequirePermission / require_permission）抛 FORBIDDEN。授权数据只存在 auth 库。
"""

import uuid
from typing import Any

from app.contracts import CurrentUser
from app.db.repository import DbSession
from app.err import BizError, CommonErr
from app.modules.rbac.permissions import Permission
from app.modules.rbac.repository import ResourceRepository


async def user_has_permission(
    db: DbSession, cur: CurrentUser, permission: Permission
) -> bool:
    """会话已激活角色的权限并集，由 auth 在裁决时算好。"""
    return permission.value in cur.permissions


async def user_permissions(db: DbSession, cur: CurrentUser) -> tuple[str, ...]:
    """当前会话（激活角色）持有的启用权限点，供 ``/admin/auth/me`` 做菜单收口。

    **不是鉴权**：每个端点仍各自 ``require_permission`` 判定；这里只回答「有哪些」。
    """
    return tuple(cur.permissions)


async def check_owner(
    db: DbSession,
    cur: CurrentUser,
    obj_id: uuid.UUID,
    model: type[Any],
    id_field: str,
    permission: Permission,
) -> bool:
    """对象级权限断言：资源属主直接放行，否则检查代管权限点。

    先确认资源存在且未软删；普通属主无需再查角色权限映射。

    *permission* 是对象级权限点（如 ``content_owner_delete``）。返回值表示
    是否通过会话角色权限取得代管资格，供服务层的二次属主校验使用。
    """
    owner_row = await ResourceRepository(db).get_owner_row(model, obj_id, id_field)
    if owner_row is None:
        raise BizError(CommonErr.FORBIDDEN)
    return await check_owner_id(db, cur, owner_row[0], permission)


async def check_owner_id(
    db: DbSession,
    cur: CurrentUser,
    owner_id: uuid.UUID,
    permission: Permission,
) -> bool:
    """同 :func:`check_owner`，但属主 id 由调用方给出（资源可属另一业务域）。

    跨域场景（如 content 校验专栏属主）不该为拿一行 owner_id 而 import 对方的 ORM 模型：
    由属主域给出的 id + 本函数完成同一套「属主放行，否则查代管权限点」判定。
    """
    if owner_id == cur.id:
        return False
    if not await user_has_permission(db, cur, permission):
        raise BizError(CommonErr.FORBIDDEN)
    return True
