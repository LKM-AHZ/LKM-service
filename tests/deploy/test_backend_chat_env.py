"""backend 必须注入 Centrifugo 配置（否则聊天 REST 静默失败）。

``/api/v1/chat/*`` 在 backend 进程内调用 Centrifugo HTTP API（订阅 token 校验在线连接、
presence 心跳、系统消息发布）。这些变量此前只在 auth/worker 的 ``x-chat-env`` 锚点里，
backend 漏了合并：单测全绿，真机表现为 subscription-token 503、heartbeat 500。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[3]  # LKM-Website

_CHAT_KEYS = {
    "LKM_CENTRIFUGO_URL",
    "LKM_CENTRIFUGO_TOKEN_SECRET",
    "LKM_CENTRIFUGO_SUBSCRIPTION_SECRET",
    "LKM_CENTRIFUGO_API_KEY",
    "LKM_CENTRIFUGO_WEBHOOK_SECRET",
}


def test_compose_backend_inherits_chat_env() -> None:
    compose = yaml.safe_load(
        (_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    )
    env: dict[str, Any] = compose["services"]["backend"].get("environment") or {}
    missing = sorted(_CHAT_KEYS - set(env))
    assert not missing, (
        f"compose backend 缺 Centrifugo 变量：{missing}"
        "（请在 backend.environment 合并 `<<: *chat-env`）"
    )
