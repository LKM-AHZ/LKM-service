"""贴纸域：``/sphere/stickers`` 兼容面（Solar SnSticker 体系的 LKM 实现）。

图片仍由 files 域的库文件承载；出参按 desktop 的 ``SnSticker`` / ``SnStickerPack`` /
``SnStickerOwnership`` 模型逐字兼容（裸 JSON）。
"""

from __future__ import annotations

from typing import Any

_exported_routers: list[Any] | None = None


def __getattr__(name: str) -> Any:
    global _exported_routers
    if name == "ROUTERS":
        if _exported_routers is None:
            from app.modules.stickers.router import router

            _exported_routers = [router]
        return _exported_routers
    if name == "GRAPHQL":
        return []
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


async def autocomplete_stickers(db: Any, prefix: str) -> list[dict[str, Any]]:
    from app.modules.stickers.service import autocomplete_stickers as impl

    return await impl(db, prefix)
