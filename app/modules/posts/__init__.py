"""帖子域：``/sphere/posts`` 兼容面（Solar SnPost 体系的 LKM 实现）。

只暴露兼容 REST 路由；发布者/账号展示复用 publisher 域的出参构造函数。
"""

from __future__ import annotations

from typing import Any

_exported_routers: list[Any] | None = None


def __getattr__(name: str) -> Any:
    global _exported_routers
    if name == "ROUTERS":
        if _exported_routers is None:
            from app.modules.posts.router import router

            _exported_routers = [router]
        return _exported_routers
    if name == "GRAPHQL":
        return []
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
