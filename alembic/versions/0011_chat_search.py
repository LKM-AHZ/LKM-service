"""chat message search index

Revision ID: 0011_chat_search
Revises: 0010_develop_discovery

Tinode 不做消息全文索引；桌面在同步到本地明文消息后上报本表，跨房间搜索由 LKM 承接。
只存明文（E2EE 房间不上报），按账号隔离。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0011_chat_search"
down_revision: str | Sequence[str] | None = "0010_develop_discovery"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID7 = sa.text("public.uuid_generate_v7()")


def upgrade() -> None:
    op.create_table(
        "chat_message_index",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("room_id", sa.String(length=64), nullable=False),
        sa.Column("message_id", sa.String(length=128), nullable=False),
        sa.Column("sender_uid", sa.String(length=64), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("message_json", sa.JSON(), nullable=False),
        sa.Column("room_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "account_id",
            "room_id",
            "message_id",
            name="uq_chat_message_index_slot",
        ),
    )
    op.create_index(
        "ix_chat_message_index_lookup",
        "chat_message_index",
        ["account_id", "sent_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_chat_message_index_lookup", table_name="chat_message_index")
    op.drop_table("chat_message_index")
