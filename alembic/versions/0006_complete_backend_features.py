"""Managed landing artwork and encrypted Bangumi account synchronization."""

import sqlalchemy as sa
from alembic import op

revision = "0006_complete_backend_features"
down_revision = "0005_post_watch_preferences"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "landing_assets",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("public.uuid_generate_v7()")),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    op.add_column("activity_bangumi_connections", sa.Column("access_token_encrypted", sa.Text()))
    op.add_column("activity_bangumi_connections", sa.Column("sync_state", sa.JSON(), nullable=False, server_default="{}"))


def downgrade() -> None:
    op.drop_column("activity_bangumi_connections", "sync_state")
    op.drop_column("activity_bangumi_connections", "access_token_encrypted")
    op.drop_table("landing_assets")
