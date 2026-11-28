"""兼容面：链接预览解析/SSRF 拒绝、域名信任策略。"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.api.compat import _parse_html
from core.config import settings
from tests.conftest import AuthUser, Client, auth_user_uid


async def _user(auth_db: AsyncSession, name: str = "alice") -> AuthUser:
    return await auth_user_uid(auth_db, username=name, nickname=name.title())


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


def test_parse_html_reads_open_graph_tags() -> None:
    html = """
    <html><head>
      <title>Fallback title</title>
      <meta property="og:title" content="OG title" />
      <meta property="og:description" content="desc" />
      <meta property="og:image" content="/cover.png" />
      <meta property="og:site_name" content="Example" />
      <link rel="icon" href="/favicon.ico" />
    </head></html>
    """
    data = _parse_html(html, "https://example.com/post")
    assert data["title"] == "OG title"
    assert data["description"] == "desc"
    assert data["image_url"] == "https://example.com/cover.png"
    assert data["favicon_url"] == "https://example.com/favicon.ico"
    assert data["site_name"] == "Example"


async def test_link_preview_rejects_private_addresses(
    client: Client, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db)
    resp = await client.get(
        "/api/v1/scrap/link",
        params={"url": "http://127.0.0.1:8000/health"},
        headers=_h(alice),
    )
    assert resp.status_code == 422, resp.text


async def test_domain_check_uses_configured_lists(
    client: Client, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "domain_blocklist", "bad.example")
    monkeypatch.setattr(settings, "domain_trusted", "good.example")

    blocked = await client.get(
        "/api/v1/stargate/domain-blocks/check",
        params={"url": "https://cdn.bad.example/a.png"},
    )
    assert blocked.status_code == 200
    assert blocked.json() == {
        "is_allowed": False,
        "is_verified": False,
        "block_reason": "domain is blocked",
    }

    verified = await client.get(
        "/api/v1/stargate/domain-blocks/check",
        params={"url": "https://good.example/a.png"},
    )
    assert verified.status_code == 200
    assert verified.json()["is_allowed"] is True
    assert verified.json()["is_verified"] is True

    neutral = await client.get(
        "/api/v1/stargate/domain-blocks/check",
        params={"url": "https://other.example/a.png"},
    )
    assert neutral.json() == {
        "is_allowed": True,
        "is_verified": False,
        "block_reason": None,
    }
