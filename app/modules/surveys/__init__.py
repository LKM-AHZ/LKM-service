"""问卷域：``/sphere/surveys`` 兼容面（Solar SnSurvey 体系的 LKM 实现）。

出参按 desktop 的 ``SnSurvey`` / ``SnSurveyWithStats`` / ``SnSurveyAnswer`` 模型逐字
兼容（裸 JSON）；问题与选项内嵌在 JSONB 里，不拆表。
"""

from __future__ import annotations

from typing import Any

_exported_routers: list[Any] | None = None


def __getattr__(name: str) -> Any:
    global _exported_routers
    if name == "ROUTERS":
        if _exported_routers is None:
            from app.modules.surveys.router import router

            _exported_routers = [router]
        return _exported_routers
    if name == "GRAPHQL":
        return []
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
