"""帖子域纯单测：翻译端点回退/已配置分支与排序白名单解析（不依赖数据库）。"""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from app.modules.posts import service as posts_service
from core.config import settings


@pytest.mark.asyncio
async def test_translate_unconfigured_returns_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "translate_endpoint", "")
    assert await posts_service.translate("hola", "en") == "hola"


@pytest.mark.asyncio
async def test_translate_configured_calls_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"translatedText": "hello"})

    monkeypatch.setattr(settings, "translate_endpoint", "http://tr.local/translate")
    monkeypatch.setattr(settings, "translate_api_key", SecretStr(""))
    monkeypatch.setattr(
        posts_service,
        "_translate_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    assert await posts_service.translate("hola", "en") == "hello"
    assert seen["url"] == "http://tr.local/translate"
    assert seen["payload"] == {
        "q": "hola",
        "source": "auto",
        "target": "en",
        "format": "text",
    }


@pytest.mark.asyncio
async def test_translate_failure_falls_back_to_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    monkeypatch.setattr(settings, "translate_endpoint", "http://tr.local/translate")
    monkeypatch.setattr(settings, "translate_api_key", SecretStr(""))
    monkeypatch.setattr(
        posts_service,
        "_translate_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    assert await posts_service.translate("hola", "en") == "hola"


def test_resolve_order_whitelist() -> None:
    assert "posts.views_total DESC" in str(
        posts_service._resolve_order("views_total", True)
    )
    asc = str(posts_service._resolve_order("views_total asc", True))
    assert "posts.views_total ASC" in asc
    fallback = str(posts_service._resolve_order("bogus", False))
    assert "posts.created_at DESC" in fallback
