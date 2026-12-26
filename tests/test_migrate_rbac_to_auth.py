"""One-time import of the service role_permissions table into auth."""

from scripts import migrate_rbac_to_auth as migrate


class _FakeResult:
    def all(self):
        return [
            ("normal:member", "content.create", True),
            ("admin:super_admin", "admin.dashboard", False),
        ]


class _FakeConn:
    async def execute(self, _stmt):
        return _FakeResult()


async def test_collect_rows_maps_table_rows_to_payloads() -> None:
    rows = await migrate.collect_rows(_FakeConn())

    assert rows == [
        {"role_name": "normal:member", "permission": "content.create", "enabled": True},
        {
            "role_name": "admin:super_admin",
            "permission": "admin.dashboard",
            "enabled": False,
        },
    ]


async def test_import_rows_posts_payload_and_returns_count(monkeypatch) -> None:
    calls = []

    async def fake_post(payload, *, auth_url, auth_token):
        calls.append((payload, auth_url, auth_token))
        return {"imported": 0}

    monkeypatch.setattr(migrate, "_post", fake_post)

    imported = await migrate.import_rows(
        [
            {
                "role_name": "platform:member",
                "permission": "bot.tool.member",
                "enabled": True,
            }
        ],
        auth_url="http://auth:8001",
        auth_token="secret",
        actor_id="actor-1",
    )

    assert imported == 0
    assert calls[0][1] == "http://auth:8001"
    assert calls[0][2] == "secret"
    assert calls[0][0]["actor_id"] == "actor-1"
    assert calls[0][0]["rows"][0]["permission"] == "bot.tool.member"


def test_main_returns_nonzero_when_import_fails(monkeypatch) -> None:
    async def fake_collect(_db_url):
        return []

    async def failing_import(*_args, **_kwargs):
        raise RuntimeError("auth down")

    monkeypatch.setattr(migrate, "collect_rows_from_db", fake_collect)
    monkeypatch.setattr(migrate, "import_rows", failing_import)

    rc = migrate.main(
        [
            "--from-db-url",
            "postgresql+asyncpg://x/y",
            "--auth-url",
            "http://auth:8001",
            "--auth-token",
            "secret",
            "--actor-id",
            "actor-1",
        ]
    )

    assert rc != 0


def test_main_returns_zero_on_success(monkeypatch) -> None:
    async def fake_collect(_db_url):
        return []

    async def fake_import(*_args, **_kwargs):
        return 0

    monkeypatch.setattr(migrate, "collect_rows_from_db", fake_collect)
    monkeypatch.setattr(migrate, "import_rows", fake_import)

    rc = migrate.main(
        [
            "--from-db-url",
            "postgresql+asyncpg://x/y",
            "--auth-url",
            "http://auth:8001",
            "--auth-token",
            "secret",
            "--actor-id",
            "actor-1",
        ]
    )

    assert rc == 0
