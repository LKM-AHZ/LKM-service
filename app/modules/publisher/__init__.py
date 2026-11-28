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
