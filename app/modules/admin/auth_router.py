"""后台登录态只读端点：monolith 保留 /admin/auth/me（S5-A2 Step1）。

4 个会话**写面**（login/refresh/logout/2fa）已迁 AUTH 进程
（``auth.admin_router``，DB 走独立 auth 库，在 auth_http seam 开时 monolith
不再 serve 该 URL → 自然 404）。本文件现仅余 /me：读取态，用 require_admin(seam-only)
+ require_permission(auth verdict 下发的权限点) 返回 id/account_level/role。
"""

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.contracts import CurrentUser
from app.db.session import get_session
from app.err import respond
from app.modules.rbac.permissions import Permission
from app.modules.rbac.service import user_permissions

from .deps import require_admin
from .permissions import require_permission

router = APIRouter(prefix="/admin", tags=["admin-auth"])


@router.get("/auth/me")
@respond
async def admin_me(
    cur: CurrentUser = require_admin,
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """当前后台登录态（需有效 admin 会话，经 seam-only require_admin + auth verdict 权限点）。

    供前端 bootAdminSession 使用；权限点由 auth 在会话裁决时算好，随 verdict 下发。

    ``permissions`` 是本会话（激活角色）**启用**权限点的并集，专门给前端做菜单收口：
    没有 ``admin.bot_panel`` 就不再渲染「机器人」分组，也提前把 ``/admin/bot/*`` 挡回
    控制台，避免「菜单能点 → iframe 换票 403 → 跳登录」的半截体验。它**不是**鉴权依据：
    每个端点仍各自 ``require_permission``。
    """
    await require_permission(db, cur, Permission.admin_dashboard)
    return {
        "id": str(cur.id),
        "account_level": cur.account_level,
        "role": cur.role,
        "permissions": list(await user_permissions(db, cur)),
        # 注册准入模式随登录态下发：前端据此决定是否渲染「准入待审」入口。
        "admission_mode": settings.admission_mode,
    }
