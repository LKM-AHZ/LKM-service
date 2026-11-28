"""E2EE / MLS 控制面：设备 KeyPackage 池、群组元数据、信封信箱、reshare 标记。

密码学全部在客户端（openmls）；服务端只做信箱与元数据，不持有群密钥或明文。
出参按桌面 ``lib/e2ee/**`` 直连的形状逐字兼容（裸 JSON）。
"""

from __future__ import annotations

import uuid
from typing import Any

_exported_routers: list[Any] | None = None


async def register_group_device(
    db: Any, *, account_id: uuid.UUID, room_id: str, device_id: str, epoch: int
) -> None:
    """房间设备加入登记（chat 适配面在 ``members/me/joined`` 时调用）。"""
    from app.modules.e2ee.service import register_group_device as impl

    await impl(
        db,
        account_id=account_id,
        room_id=room_id,
        device_id=device_id,
        epoch=epoch,
    )


def __getattr__(name: str) -> Any:
    global _exported_routers
    if name == "ROUTERS":
        if _exported_routers is None:
            from app.modules.e2ee.router import router

            _exported_routers = [router]
        return _exported_routers
    if name == "GRAPHQL":
        return []
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
