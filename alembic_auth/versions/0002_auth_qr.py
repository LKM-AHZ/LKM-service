"""auth_qr_sessions: 扫码 / 设备码登录会话

Revision ID: 0002_auth_qr
Revises: 0001_auth_baseline

新设备建会话并轮询；已登录设备扫码批准时签发令牌暂存于此，新设备一次性取走。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002_auth_qr"
down_revision: str | Sequence[str] | None = "0001_auth_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "auth_qr_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("device_hash", sa.String(length=64), nullable=False),
        sa.Column("device_name", sa.String(length=128), nullable=False),
        sa.Column("platform", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("user_code", sa.String(length=16), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("token_json", sa.JSON(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_code", name="uq_auth_qr_sessions_code"),
    )
    op.create_index(
        "ix_auth_qr_sessions_device",
        "auth_qr_sessions",
        ["device_hash", "status"],
    )


def downgrade() -> None:
    op.drop_index("ix_auth_qr_sessions_device", table_name="auth_qr_sessions")
    op.drop_table("auth_qr_sessions")
