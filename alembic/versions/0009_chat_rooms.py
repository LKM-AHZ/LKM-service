"""chat domain: room groups / member state / room MLS flag

Revision ID: 0009_chat_rooms
Revises: 0008_e2ee

Tinode 没有「房间分组」「成员通知级别/禁言截止」与房间 MLS 标记；这些桌面业务状态
落 LKM。成员态以 Tinode uid 为键（桌面成员行与禁言接口都用 uid）。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0009_chat_rooms"
down_revision: str | Sequence[str] | None = "0008_e2ee"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID7 = sa.text("public.uuid_generate_v7()")


def upgrade() -> None:
    op.create_table(
        "chat_groups",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("color", sa.String(length=32), nullable=True),
        sa.Column("icon", sa.String(length=200), nullable=True),
        sa.Column("order_index", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_chat_groups_account", "chat_groups", ["account_id", "order_index"]
    )

    op.create_table(
        "chat_group_rooms",
        sa.Column("group_id", sa.Uuid(), nullable=False),
        sa.Column("room_id", sa.String(length=64), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["group_id"], ["chat_groups.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("group_id", "room_id"),
    )
    op.create_index(
        "ix_chat_group_rooms_room", "chat_group_rooms", ["room_id"]
    )

    op.create_table(
        "chat_member_states",
        sa.Column("room_id", sa.String(length=64), nullable=False),
        sa.Column("account_id", sa.String(length=64), nullable=False),
        sa.Column("notify_level", sa.Integer(), nullable=True),
        sa.Column("break_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("nick", sa.String(length=100), nullable=True),
        sa.Column("timeout_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("room_id", "account_id"),
    )
    op.create_index(
        "ix_chat_member_states_room", "chat_member_states", ["room_id"]
    )

    op.create_table(
        "chat_room_mls",
        sa.Column("room_id", sa.String(length=64), nullable=False),
        sa.Column("encryption_mode", sa.Integer(), nullable=False),
        sa.Column("mls_group_id", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("room_id"),
    )

    op.create_table(
        "chat_calls",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("room_id", sa.String(length=64), nullable=False),
        sa.Column("call_id", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_chat_calls_room", "chat_calls", ["room_id", "ended_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_chat_calls_room", table_name="chat_calls")
    op.drop_table("chat_calls")
    op.drop_table("chat_room_mls")
    op.drop_index(
        "ix_chat_member_states_room", table_name="chat_member_states"
    )
    op.drop_table("chat_member_states")
    op.drop_index(
        "ix_chat_group_rooms_room", table_name="chat_group_rooms"
    )
    op.drop_table("chat_group_rooms")
    op.drop_index("ix_chat_groups_account", table_name="chat_groups")
    op.drop_table("chat_groups")
