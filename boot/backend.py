"""backend（ASGI）进程入口：装配后暴露业务 FastAPI app（不含 auth 路由）。
"""

from __future__ import annotations

from boot.assemble import assemble

assemble()

from app.main import app  # noqa: E402  # 必须在 assemble() 之后

__all__ = ["app"]
