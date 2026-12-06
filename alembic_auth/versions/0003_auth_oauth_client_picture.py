"""OAuth 客户端图标

Revision ID: 0003_auth_oauth_client_picture
Revises: 0002_auth_session_metadata
Create Date: 2026-12-06

已注册的 OAuth 客户端增加 ``picture_id``（业务库 files 的裸 uuid），桌面
「已授权应用」页据此显示应用图标。新库由 ``create_all`` 直接带出；本迁移
只用 ``IF NOT EXISTS`` 补齐既存库。
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_auth_oauth_client_picture"
down_revision: str | Sequence[str] | None = "0002_auth_session_metadata"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE oauth_clients ADD COLUMN IF NOT EXISTS picture_id UUID"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE oauth_clients DROP COLUMN IF EXISTS picture_id")
