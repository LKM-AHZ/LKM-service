"""One-time import of service ``role_permissions`` rows into auth.

Run before switching service permission checks to auth. Idempotent: auth's
import endpoint uses ``ON CONFLICT DO NOTHING``. This is an operations script,
not application code; it exits non-zero when auth rejects or is unreachable.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

import httpx
from sqlalchemy import Boolean, Column, MetaData, String, Table, select
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

_TABLE = Table(
    "role_permissions",
    MetaData(),
    Column("role_name", String),
    Column("permission", String),
    Column("enabled", Boolean),
)


async def collect_rows(conn: AsyncConnection) -> list[dict[str, object]]:
    """Map table rows to the auth import payload."""
    result = await conn.execute(
        select(_TABLE.c.role_name, _TABLE.c.permission, _TABLE.c.enabled)
    )
    return [
        {"role_name": role_name, "permission": permission, "enabled": bool(enabled)}
        for role_name, permission, enabled in result.all()
    ]


async def collect_rows_from_db(db_url: str) -> list[dict[str, object]]:
    engine = create_async_engine(db_url)
    try:
        async with engine.connect() as conn:
            return await collect_rows(conn)
    finally:
        await engine.dispose()


async def _post(
    payload: dict[str, object], *, auth_url: str, auth_token: str
) -> dict:
    async with httpx.AsyncClient(
        base_url=auth_url.rstrip("/"),
        headers={"Authorization": f"Bearer {auth_token}"},
        timeout=30.0,
    ) as client:
        resp = await client.post(
            "/api/v1/auth/internal/role-permissions/import", json=payload
        )
        resp.raise_for_status()
        data = resp.json()
    if not isinstance(data, dict):
        raise ValueError("auth returned a non-object body")
    return data


async def import_rows(
    rows: list[dict[str, object]],
    *,
    auth_url: str,
    auth_token: str,
    actor_id: str,
) -> int:
    if not rows:
        return 0
    data = await _post(
        {"actor_id": actor_id, "rows": rows},
        auth_url=auth_url,
        auth_token=auth_token,
    )
    return int(data.get("imported", 0))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-db-url", required=True)
    parser.add_argument("--auth-url", required=True)
    parser.add_argument("--auth-token", required=True)
    parser.add_argument(
        "--actor-id",
        required=True,
        help="auth user id holding auth.permission.grant",
    )
    args = parser.parse_args(argv)

    try:
        rows = asyncio.run(collect_rows_from_db(args.from_db_url))
        imported = asyncio.run(
            import_rows(
                rows,
                auth_url=args.auth_url,
                auth_token=args.auth_token,
                actor_id=args.actor_id,
            )
        )
    except Exception as exc:
        print(f"migrate_rbac_to_auth failed: {exc}", file=sys.stderr)
        return 1
    print(f"imported {imported} role-permission rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
