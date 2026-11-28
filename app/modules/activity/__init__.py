"""活动域：桌面 ``/pulsar/*`` 兼容面（在线会话、播放记录、收藏/作品状态、目录、评价）。

出参按桌面手写的 ``Pulsar*`` 模型逐字兼容（裸 JSON，snake_case）。模块名取 ``activity``
而非 ``pulsar``：后者在本仓库指消息总线，容易混淆。
"""

from __future__ import annotations

from typing import Any

_exported_routers: list[Any] | None = None


def __getattr__(name: str) -> Any:
    global _exported_routers
    if name == "ROUTERS":
        if _exported_routers is None:
            from app.modules.activity.router import router

            _exported_routers = [router]
        return _exported_routers
    if name == "GRAPHQL":
        return []
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
