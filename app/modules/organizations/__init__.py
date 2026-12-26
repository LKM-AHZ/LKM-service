"""组织域：组织、成员/邀请、订阅、开关、域名、标签与统计。

对外只暴露 ``/sphere/organizations`` 与 ``/sphere/posts/tags`` 兼容路由；跨模块读取
内容统计走 ``core.ports.content``。内容默认归属个人账号，组织用于协作与署名。
"""

from __future__ import annotations

from typing import Any

_exported_routers: list[Any] | None = None


def __getattr__(name: str) -> Any:
    global _exported_routers
    if name == "ROUTERS":
        if _exported_routers is None:
            from app.modules.organizations.router import router, tags_router

            _exported_routers = [router, tags_router]
        return _exported_routers
    if name == "GRAPHQL":
        return []
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


async def developer_organization(
    db: Any, organization_id: Any, actor_id: Any
) -> dict[str, Any]:
    from app.err import BizError, CommonErr
    from app.modules.organizations.models import ROLE_OWNER, Organization
    from app.modules.organizations.service import organization_out, require_role

    organization = await db.get(Organization, organization_id)
    if organization is None or organization.deleted_at is not None:
        raise BizError(CommonErr.NOT_FOUND, "organization not found")
    await require_role(db, organization, actor_id, ROLE_OWNER)
    return organization_out(organization).model_dump(mode="json")
