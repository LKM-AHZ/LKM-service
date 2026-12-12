"""聊天域：Tinode 之外的业务面（身份映射、邀请、举报、封禁）。模块公共 API。"""

from __future__ import annotations

from typing import Any

_exported_routers: list[Any] | None = None


def __getattr__(name: str) -> Any:
    global _exported_routers
    if name == "ROUTERS":
        if _exported_routers is None:
            from app.modules.chat.router import admin_router, router

            from app.modules.chat.router_messages import router as messages_router

            _exported_routers = [router, admin_router, messages_router]
        return _exported_routers
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
