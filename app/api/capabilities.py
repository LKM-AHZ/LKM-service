"""服务端能力声明：`/meta` 与桌面端可选功能开关共用的唯一事实源。

桌面端通过 `serverCapabilitiesProvider`（`lib/core/server_compatibility.dart`）
读取这份映射来决定可选功能入口；新增能力时在此登记并注明实现入口，
不要在路由里各自硬编码开关。
"""

from typing import Any

from app.config import settings

# 每项能力必须指向真实实现；"enabled" 为 False 表示服务端明确未提供。
CAPABILITIES: dict[str, dict[str, Any]] = {
    # Anonymous POST /weather/snapshot; optional in older desktop deployments.
    "weather": {"enabled": True, "revision": 1},
    # 账号组织关系：app/modules/accounts/router.py 的 /stargate/affiliations*。
    "affiliations": {"enabled": True, "revision": 1},
    # 聊天文件分享：app/modules/chat 的附件上传与 messages.sync.file 事件行。
    "chat_files": {"enabled": True, "revision": 1},
    # 聊天上传占位：POST /chat/rooms/{id}/messages/placeholder 创建占位行，
    # 客户端经 messages.sync.finalize 事件行 finalize（app/modules/chat/message_service.py）。
    "chat_placeholder": {"enabled": True, "revision": 1},
}


def capabilities_payload() -> dict[str, Any]:
    """`/meta` 返回的能力声明载荷。"""
    return {
        "capabilities": {
            **CAPABILITIES,
            "weather": {
                "enabled": settings.weather_enabled,
                "revision": 1,
                "direct_fallback": settings.weather_enabled
                and settings.weather_open_meteo_mode == "noncommercial",
            },
        }
    }
