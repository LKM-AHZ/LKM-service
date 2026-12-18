"""发布者域：创作者中心的发布者、成员/邀请、订阅、开关、域名、标签与统计。

对外只暴露 ``/sphere`` 兼容路由；跨模块读取内容统计走 ``core.ports.content``。
"""

from __future__ import annotations

from typing import Any

_exported_routers: list[Any] | None = None


def __getattr__(name: str) -> Any:
    global _exported_routers
    if name == "ROUTERS":
        if _exported_routers is None:
            from app.modules.publisher.router import router, tags_router

            _exported_routers = [router, tags_router]
        return _exported_routers
    if name == "GRAPHQL":
        return []
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


async def developer_publisher(
    db: Any, publisher_id: Any, actor_id: Any
) -> dict[str, Any]:
    from app.err import BizError, CommonErr
    from app.modules.publisher.models import ROLE_OWNER, Publisher
    from app.modules.publisher.service import publisher_out, require_role

    publisher = await db.get(Publisher, publisher_id)
    if publisher is None or publisher.deleted_at is not None:
        raise BizError(CommonErr.NOT_FOUND, "publisher not found")
    await require_role(db, publisher, actor_id, ROLE_OWNER)
    return publisher_out(publisher).model_dump(mode="json")
