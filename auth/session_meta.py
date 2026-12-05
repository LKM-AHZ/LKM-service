"""请求级会话元数据：把 IP / UA / 设备标识带进 refresh_tokens。

令牌签发散落在登录、2FA、扫码、OAuth、Web 共享会话等多条路径，逐个端点传参既容易漏，
又会把 ``issue_session_tokens`` 的签名撑满。这里用请求中间件把元数据放进 ``ContextVar``，
签发实现（:func:`auth.service_auth.store_refresh_token`）直接读取；刷新轮换等没有原始请求
语义的路径则显式传入继承后的 :class:`SessionContext`。

位置信息**只**取自反向代理已经判定的可信地理头（Cloudflare ``CF-IPC*``）；没有就是
``None``，不按 IP 编造城市。
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response

from core.client_ip import client_ip

# 与桌面 SnAuthDevice.platform 同一编码；0 表示未知。
PLATFORM_UNKNOWN = 0
PLATFORM_WEB = 1
PLATFORM_IOS = 2
PLATFORM_ANDROID = 3
PLATFORM_MACOS = 4
PLATFORM_WINDOWS = 5
PLATFORM_LINUX = 6


@dataclass(frozen=True)
class SessionContext:
    """一次会话签发要落库的客户端侧信息（全部可空，缺就不写）。"""

    device_id: str | None = None
    device_name: str | None = None
    platform: int = PLATFORM_UNKNOWN
    ip_address: str | None = None
    user_agent: str | None = None
    location: dict[str, Any] | None = None
    label: str | None = None
    parent_id: uuid.UUID | None = None

    def merged_with(self, fallback: SessionContext | None) -> SessionContext:
        """用当前请求覆盖继承值；空值回落到旧会话（刷新轮换用）。"""
        if fallback is None:
            return self
        return SessionContext(
            device_id=self.device_id or fallback.device_id,
            device_name=self.device_name or fallback.device_name,
            platform=self.platform or fallback.platform,
            ip_address=self.ip_address or fallback.ip_address,
            user_agent=self.user_agent or fallback.user_agent,
            location=self.location or fallback.location,
            label=self.label or fallback.label,
            parent_id=self.parent_id or fallback.parent_id,
        )


_current: ContextVar[SessionContext | None] = ContextVar(
    "auth_session_context", default=None
)


def current() -> SessionContext | None:
    """当前请求捕获的会话元数据；无请求上下文（后台任务/直调）时为 None。"""
    return _current.get()


def build_context(
    *,
    device_id: str | None = None,
    device_name: str | None = None,
    platform: int = PLATFORM_UNKNOWN,
    ip_address: str | None = None,
    user_agent: str | None = None,
    location: dict[str, Any] | None = None,
    label: str | None = None,
    parent_id: uuid.UUID | None = None,
) -> SessionContext:
    """显式构造上下文（Web 共享会话按请求体覆盖设备信息时用）。"""
    return SessionContext(
        device_id=_short(device_id, 128),
        device_name=_short(device_name, 200),
        platform=platform if platform in range(1, 7) else PLATFORM_UNKNOWN,
        ip_address=_short(ip_address, 45),
        user_agent=_short(user_agent, 500),
        location=location,
        label=_short(label, 200),
        parent_id=parent_id,
    )


def _short(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    return text[:limit]


def _platform_and_name(user_agent: str | None) -> tuple[int, str | None]:
    """从 UA 粗分平台并取一个可读设备名；无法识别时返回 (0, None)。"""
    if not user_agent:
        return PLATFORM_UNKNOWN, None
    ua = user_agent.lower()
    # 桌面 Web 构建的 UA 形如 ``Solian/x+y (Web; ...)``；普通浏览器 UA 不含 Solian。
    if "solian" in ua and "web;" in ua:
        platform = PLATFORM_WEB
    elif "android" in ua:
        platform = PLATFORM_ANDROID
    elif "iphone" in ua or "ipad" in ua or "ios" in ua:
        platform = PLATFORM_IOS
    elif "mac os" in ua or "macos" in ua:
        platform = PLATFORM_MACOS
    elif "windows" in ua:
        platform = PLATFORM_WINDOWS
    elif "linux" in ua:
        platform = PLATFORM_LINUX
    elif "mozilla" in ua or "applewebkit" in ua or "safari" in ua:
        platform = PLATFORM_WEB
    else:
        return PLATFORM_UNKNOWN, None

    name = _device_name_from_ua(user_agent, platform)
    return platform, name


def _device_name_from_ua(user_agent: str, platform: int) -> str | None:
    """取 UA 括号内最具体的产品/主机名；拿不到就回落到平台标签。"""
    inner: str | None = None
    start = user_agent.find("(")
    end = user_agent.rfind(")")
    if 0 <= start < end:
        inner = user_agent[start + 1 : end]
    parts = [part.strip() for part in (inner or "").split(";") if part.strip()]
    if platform in (PLATFORM_ANDROID, PLATFORM_IOS) and len(parts) >= 2:
        return parts[1] or None
    if platform == PLATFORM_WEB:
        return "Web browser"
    if parts:
        return parts[-1] or None
    return None


def _location_from_headers(request: Request) -> dict[str, Any] | None:
    """Cloudflare 地理头 → SnGeoIpLocation 形状；没有可信头则返回 None。"""
    country_code = _short(request.headers.get("cf-ipcountry"), 8)
    city = _short(request.headers.get("cf-ipcity"), 100)
    latitude = _float(request.headers.get("cf-iplatitude"))
    longitude = _float(request.headers.get("cf-iplongitude"))
    if not any(value is not None for value in (country_code, city, latitude, longitude)):
        return None
    return {
        "country_code": country_code,
        "country": None,
        "city": city,
        "latitude": latitude,
        "longitude": longitude,
    }


def _float(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def from_request(request: Request) -> SessionContext:
    """从当前 HTTP 请求解析会话元数据（纯函数，便于单测）。"""
    user_agent = _short(request.headers.get("user-agent"), 500)
    platform, device_name = _platform_and_name(user_agent)
    return SessionContext(
        device_id=_short(request.headers.get("x-device-id"), 128),
        device_name=device_name,
        platform=platform,
        ip_address=_short(client_ip(request), 45),
        user_agent=user_agent,
        location=_location_from_headers(request),
    )


def install_middleware(application: FastAPI) -> None:
    """把请求元数据放进 ContextVar；退出请求时复位，避免串请求。"""

    @application.middleware("http")
    async def _capture_session_meta(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        token = _current.set(from_request(request))
        try:
            return await call_next(request)
        finally:
            _current.reset(token)
