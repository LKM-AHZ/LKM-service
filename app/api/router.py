from typing import Any

from fastapi import APIRouter

from app.api.compat import router as compat_router
from app.api.quota import router as quota_router
from app.modules import registry
from app.ws.router import router as ws_router

api_router = APIRouter()


@api_router.get("/meta")
async def meta() -> dict[str, Any]:
    """能力声明（Solar `/meta` 兼容面）。桌面只据此决定 affiliations 入口是否显示。"""
    return {
        "capabilities": {
            "affiliations": {"enabled": True, "revision": 1},
            "chat_files": {"enabled": True, "revision": 1},
        }
    }

# 业务 REST 出口由 registry.MODULES 汇总；模型与任务另在 app.bootstrap 登记。
for _name in registry.MODULES:
    for _r in registry.routers_of(_name):
        api_router.include_router(_r)

# 非业务模块的横切路由保持显式挂载：配额（只读）与 WebSocket。
# auth 路由只由独立 AUTH 进程提供。
api_router.include_router(quota_router)
api_router.include_router(ws_router)
# 桌面兼容面：链接预览与域名信任校验。
api_router.include_router(compat_router)
