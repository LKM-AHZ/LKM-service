"""Authoritative chat storage, opaque legacy identifiers retained.

Revision ID: 0006_chat_realtime
Revises: 0005_drop_role_permissions
"""

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0006_chat_realtime"
down_revision = "0005_drop_role_permissions"
branch_labels = None
depends_on = None


def _create_table(name: str, *columns: Any) -> None:
    # The optional create_all path may already have created these exact tables.
    op.create_table(name, *columns, if_not_exists=True)


def upgrade() -> None:
    op.execute("ALTER TABLE notification_tokens ADD COLUMN IF NOT EXISTS device_id VARCHAR(128)")
    _create_table(
        "chat_rooms",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("owner_id", sa.String(64), nullable=False),
        sa.Column("public", sa.JSON(), nullable=False),
        sa.Column("is_public", sa.Boolean(), nullable=False),
        sa.Column("last_seq", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
    )
    _create_table(
        "chat_members",
        sa.Column("room_id", sa.String(64), sa.ForeignKey("chat_rooms.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("account_id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("left_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_chat_members_user", "chat_members", ["user_id", "room_id"], if_not_exists=True)
    _create_table(
        "chat_messages",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("room_id", sa.String(64), sa.ForeignKey("chat_rooms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sender_id", sa.String(64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("hidden_for", sa.JSON(), nullable=False),
        sa.Column("legacy_head", sa.JSON()),
        sa.Column("client_msg_id", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("edited_at", sa.DateTime(timezone=True)),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("recalled_by", sa.String(64)),
        sa.UniqueConstraint("room_id", "seq", name="uq_chat_messages_room_seq"),
        sa.UniqueConstraint("room_id", "sender_id", "client_msg_id", name="uq_chat_messages_client"),
    )
    _create_table(
        "chat_read_cursors",
        sa.Column("room_id", sa.String(64), sa.ForeignKey("chat_rooms.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("account_id", sa.String(64), primary_key=True),
        sa.Column("read_seq", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    _create_table(
        "chat_import_progress",
        sa.Column("source", sa.String(64), primary_key=True),
        sa.Column("room_id", sa.String(64), primary_key=True),
        sa.Column("max_seq", sa.Integer(), nullable=False),
        sa.Column("messages", sa.Integer(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    _create_table(
        "chat_push_deliveries",
        sa.Column("message_id", sa.String(128), primary_key=True),
        sa.Column("device_id", sa.Uuid(), primary_key=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("notification_tokens", "device_id")
    for name in ("chat_push_deliveries", "chat_import_progress", "chat_read_cursors", "chat_messages", "chat_members", "chat_rooms"):
        op.drop_table(name)
