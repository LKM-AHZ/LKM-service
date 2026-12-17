"""设备心跳、状态历史与文件媒体元数据。"""

import sqlalchemy as sa
from alembic import op

revision = "0007_remaining_backend_features"
down_revision = "0006_complete_backend_features"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "library_files",
        sa.Column("media_meta", sa.JSON(), nullable=False, server_default="{}"),
    )
    op.create_table(
        "account_presence",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("device_id", sa.String(128), primary_key=True),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("last_active_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_account_presence_expires_at", "account_presence", ["expires_at"]
    )
    op.create_table(
        "account_status_history",
        sa.Column(
            "id",
            sa.Uuid(),
            primary_key=True,
            server_default=sa.text("public.uuid_generate_v7()"),
        ),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_account_status_history_user_id", "account_status_history", ["user_id"]
    )
    op.execute("""INSERT INTO account_status_history (user_id, data, started_at, ended_at)
        SELECT user_id, json_build_object(
            'id', id, 'attitude', attitude, 'type', type, 'label', label, 'symbol', symbol,
            'is_online', false, 'is_idle', false, 'is_customized', true, 'is_automated', false,
            'account_id', user_id, 'meta', meta, 'cleared_at', cleared_at,
            'created_at', created_at, 'updated_at', updated_at, 'deleted_at', null,
            'icon', CASE WHEN icon_id IS NULL THEN NULL ELSE json_build_object('id', icon_id, 'mime_type', 'image/*') END,
            'background', CASE WHEN background_id IS NULL THEN NULL ELSE json_build_object('id', background_id, 'mime_type', 'image/*') END
        ), created_at, cleared_at FROM account_statuses""")


def downgrade() -> None:
    op.drop_table("account_status_history")
    op.drop_table("account_presence")
    op.drop_column("library_files", "media_meta")
