"""会话设备元数据、展示徽章与账号激活时刻

Revision ID: 0002_auth_session_metadata
Revises: 0001_auth_baseline
Create Date: 2026-12-05

新库由 ``auth_metadata.create_all`` 直接带出这些列；本迁移负责把既存库补齐
（全部 ``IF NOT EXISTS``，重复执行安全）。
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002_auth_session_metadata"
down_revision: str | Sequence[str] | None = "0001_auth_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REFRESH_TOKEN_COLUMNS = (
    "ADD COLUMN IF NOT EXISTS device_id VARCHAR(128)",
    "ADD COLUMN IF NOT EXISTS device_name VARCHAR(200)",
    "ADD COLUMN IF NOT EXISTS label VARCHAR(200)",
    "ADD COLUMN IF NOT EXISTS platform INTEGER NOT NULL DEFAULT 0",
    "ADD COLUMN IF NOT EXISTS ip_address VARCHAR(45)",
    "ADD COLUMN IF NOT EXISTS user_agent VARCHAR(500)",
    "ADD COLUMN IF NOT EXISTS location JSON",
    "ADD COLUMN IF NOT EXISTS trusted BOOLEAN NOT NULL DEFAULT FALSE",
    "ADD COLUMN IF NOT EXISTS parent_id UUID",
    "ADD COLUMN IF NOT EXISTS last_used_at TIMESTAMPTZ",
)


def upgrade() -> None:
    for ddl in _REFRESH_TOKEN_COLUMNS:
        op.execute(f"ALTER TABLE refresh_tokens {ddl}")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_refresh_tokens_parent_id "
        "ON refresh_tokens (parent_id)"
    )
    op.execute(
        "ALTER TABLE oauth_auth_codes "
        "ADD COLUMN IF NOT EXISTS parent_session_id UUID"
    )
    op.execute(
        "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS active_badge JSON"
    )
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS activated_at TIMESTAMPTZ"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_refresh_tokens_parent_id")
    for column in (
        "parent_id",
        "last_used_at",
        "trusted",
        "location",
        "user_agent",
        "ip_address",
        "platform",
        "label",
        "device_name",
        "device_id",
    ):
        op.execute(f"ALTER TABLE refresh_tokens DROP COLUMN IF EXISTS {column}")
    op.execute(
        "ALTER TABLE oauth_auth_codes DROP COLUMN IF EXISTS parent_session_id"
    )
    op.execute("ALTER TABLE profiles DROP COLUMN IF EXISTS active_badge")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS activated_at")
