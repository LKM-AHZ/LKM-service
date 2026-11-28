"""桌面兼容面：链接预览与外链信任校验（``/scrap/link``、``/stargate/domain-blocks/check``）。

两者都替代旧 Solar 的同名端点，供桌面端 Markdown 嵌入与远程图片加载使用。链接
预览抓取外部页面，按 SSRF 威胁模型收紧：只允许 http(s)、解析 DNS 后拒绝私网/
保留地址、逐跳校验重定向、限制响应体大小与超时。信任策略由配置驱动——本服务
没有旧的动态黑名单来源，命中 ``domain_blocklist`` 拒绝、命中 ``domain_trusted``
免长按确认，默认两者皆空（中性）。
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import re
import socket
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import APIRouter, Depends, Query

from core.config import settings
from core.contracts import CurrentUser
from core.err import BizError, CommonErr
from core.ports.authz import get_current_user

router = APIRouter(tags=["compat"])

_MAX_REDIRECTS = 3
_REDIRECT_CODES = {301, 302, 303, 307, 308}


def _split_hosts(raw: str) -> tuple[str, ...]:
    return tuple(h.strip().lower().strip(".") for h in raw.split(",") if h.strip())


def _host_matches(host: str, entries: tuple[str, ...]) -> bool:
    """主机名等于条目，或是其子域（``example.com`` 命中 ``a.example.com``）。"""
    host = host.lower().strip(".")
    return any(host == e or host.endswith(f".{e}") for e in entries)


async def _assert_public_url(url: str) -> None:
    """拒绝非 http(s) 与解析到私网/保留地址的目标（含 DNS rebinding 的一次性检查）。"""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise BizError(CommonErr.INVALID_INPUT, "only http(s) urls are allowed")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            parsed.hostname, None, type=socket.SOCK_STREAM
        )
    except socket.gaierror:
        raise BizError(CommonErr.INVALID_INPUT, "host does not resolve") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise BizError(CommonErr.INVALID_INPUT, "private address rejected")


class _MetaParser(HTMLParser):
    """抽出 og/twitter/description 等标签；不依赖第三方解析库。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title: str | None = None
        self.meta: dict[str, str] = {}
        self.favicon: str | None = None
        self._in_title = False
        self._title_parts: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        values = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (
                values.get("property")
                or values.get("name")
                or values.get("itemprop")
                or ""
            ).lower()
            content = (values.get("content") or "").strip()
            if key and content and key not in self.meta:
                self.meta[key] = content
        elif tag == "link":
            rel = (values.get("rel") or "").lower()
            href = (values.get("href") or "").strip()
            if href and "icon" in rel and not self.favicon:
                self.favicon = href

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
            title = " ".join(self._title_parts).strip()
            if title:
                self.title = re.sub(r"\s+", " ", title)

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)


def _first(meta: dict[str, str], *keys: str) -> str | None:
    for key in keys:
        value = meta.get(key)
        if value:
            return value
    return None


def _parse_html(html: str, base_url: str) -> dict[str, Any]:
    parser = _MetaParser()
    with contextlib.suppress(Exception):
        parser.feed(html)
    meta = parser.meta
    image = _first(meta, "og:image", "og:image:url", "twitter:image")
    favicon = parser.favicon or _first(meta, "icon", "shortcut icon")
    return {
        "type": "link",
        "url": base_url,
        "title": _first(meta, "og:title", "twitter:title") or parser.title,
        "description": _first(
            meta, "og:description", "twitter:description", "description"
        ),
        "image_url": urljoin(base_url, image) if image else None,
        "favicon_url": urljoin(base_url, favicon) if favicon else None,
        "site_name": _first(meta, "og:site_name", "application-name"),
        "content_type": _first(meta, "og:type"),
        "author": _first(meta, "author", "article:author"),
        "published_date": _first(
            meta, "article:published_time", "og:published_time"
        ),
    }


async def _fetch_preview(url: str) -> dict[str, Any]:
    timeout = settings.link_preview_timeout_s
    limit = settings.link_preview_max_bytes
    current = url
    async with httpx.AsyncClient(
        timeout=timeout,
        headers={"User-Agent": "LKMBot/1.0 (+link-preview)"},
        follow_redirects=False,
    ) as client:
        for _ in range(_MAX_REDIRECTS + 1):
            await _assert_public_url(current)
            try:
                request = client.build_request("GET", current)
                response = await client.send(request, stream=True)
            except httpx.HTTPError:
                raise BizError(
                    CommonErr.INVALID_INPUT, "failed to fetch url"
                ) from None
            try:
                if response.status_code in _REDIRECT_CODES:
                    location = response.headers.get("location")
                    if not location:
                        raise BizError(
                            CommonErr.INVALID_INPUT, "redirect without location"
                        )
                    current = urljoin(current, location)
                    continue
                if response.status_code >= 400:
                    raise BizError(
                        CommonErr.INVALID_INPUT, "upstream rejected url"
                    )
                content_type = response.headers.get("content-type", "")
                if "html" not in content_type.lower():
                    return {
                        "type": "link",
                        "url": current,
                        "title": None,
                        "description": None,
                        "image_url": None,
                        "favicon_url": None,
                        "site_name": None,
                        "content_type": content_type.split(";")[0] or None,
                        "author": None,
                        "published_date": None,
                    }
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) >= limit:
                        break
                encoding = response.encoding or "utf-8"
                return _parse_html(
                    bytes(body).decode(encoding, errors="replace"), current
                )
            finally:
                await response.aclose()
    raise BizError(CommonErr.INVALID_INPUT, "too many redirects")


@router.get("/scrap/link")
async def scrap_link(
    url: str = Query(min_length=8, max_length=2048),
    _cur: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    """抓取外链的标题/描述/封面，供桌面 Markdown 预览卡片使用。"""
    return await _fetch_preview(url)


@router.get("/stargate/domain-blocks/check")
async def check_domain(
    url: str = Query(min_length=1, max_length=2048),
) -> dict[str, Any]:
    """外链信任检查：blocklist 拒绝、trusted 免确认，其余中性。"""
    host = urlparse(url).hostname
    if not host:
        raise BizError(CommonErr.INVALID_INPUT, "invalid url")
    blocked = _host_matches(host, _split_hosts(settings.domain_blocklist))
    verified = _host_matches(host, _split_hosts(settings.domain_trusted))
    return {
        "is_allowed": not blocked,
        "is_verified": verified and not blocked,
        "block_reason": "domain is blocked" if blocked else None,
    }
