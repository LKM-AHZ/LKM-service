"""chat message pins

Revision ID: 0004_chat_message_pins
Revises: 0003_drop_treehole_tables
Create Date: 2026-12-06

Tinode 没有服务端置顶存储：新增 ``chat_message_pins``，保留置顶者、到期时间与
消息快照，替代桌面扫最近 200 条 pin/unpin 事件重建列表的做法。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_chat_message_pins"
down_revision: str | Sequence[str] | None = "0003_drop_treehole_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chat_message_pins",
        sa.Column("room_id", sa.String(length=64), nullable=False),
        sa.Column("message_id", sa.String(length=128), nullable=False),
        sa.Column("pinned_by", sa.Uuid(), nullable=False),
        sa.Column(
            "expires_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("message_json", sa.JSON(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("public.uuid_generate_v7()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "room_id", "message_id", name="uq_chat_message_pins_slot"
        ),
    )
    op.create_index(
        "ix_chat_message_pins_room",
        "chat_message_pins",
        ["room_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_chat_message_pins_room", table_name="chat_message_pins"
    )
    op.drop_table("chat_message_pins")
