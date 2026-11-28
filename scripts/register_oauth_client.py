"""注册一个 OAuth 客户端（op 手动执行；无后台 UI）。

用法：
    python scripts/register_oauth_client.py \
        --client-id myapp --name "My App" \
        --redirect https://myapp.example/callback \
        --scope read --scope write [--public]

``--public`` 不生成 secret（必须 PKCE）；不给则生成并打印一次，用于 confidential
换码与 Web App Connect 的 HMAC 签名。
"""

from __future__ import annotations

import argparse
import asyncio
import secrets

from auth.db.session import new_auth_session
from auth.models_oauth import OAuthClient


async def _main(args: argparse.Namespace) -> None:
    secret = None if args.public else secrets.token_urlsafe(32)
    async with await new_auth_session() as db:
        db.add(
            OAuthClient(
                client_id=args.client_id,
                name=args.name,
                description=args.description,
                website=args.website,
                redirect_uris=args.redirect,
                scopes=args.scope or ["read"],
                secret=secret,
            )
        )
        await db.commit()
    print(f"client_id={args.client_id}")
    if secret:
        print(f"client_secret={secret}  # 只显示这一次")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--description", default=None)
    parser.add_argument("--website", default=None)
    parser.add_argument("--redirect", action="append", default=[])
    parser.add_argument("--scope", action="append", default=[])
    parser.add_argument("--public", action="store_true")
    asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    main()
