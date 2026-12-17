"""chat_rooms：群公告、全员禁言、群号。

Revision ID: 0003_chat_room_announcement_mute_number
Revises: 0002_chat_room_max_members

- ``announcement`` / ``announcement_updated_at`` / ``announcement_author_id``：
  群主与管理员可编辑的群公告，随房间广播。
- ``mute_all``：全员禁言开关，打开后普通成员不能发言。
- ``room_number``：短数字群号，由序列分配；已有群聊在迁移里回填。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_chat_room_announcement_mute_number"
down_revision: str | Sequence[str] | None = "0002_chat_room_max_members"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 群号起始值；8 位起步，避免和短房间 id 混淆，也留出手输的容错空间。
ROOM_NUMBER_START = 10_000_000


def upgrade() -> None:
    op.add_column("chat_rooms", sa.Column("announcement", sa.Text(), nullable=True))
    op.add_column(
        "chat_rooms",
        sa.Column("announcement_updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "chat_rooms",
        sa.Column("announcement_author_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "chat_rooms",
        sa.Column(
            "mute_all",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "chat_rooms", sa.Column("room_number", sa.BigInteger(), nullable=True)
    )
    op.execute(
        f"CREATE SEQUENCE IF NOT EXISTS chat_room_number_seq "
        f"AS bigint START WITH {ROOM_NUMBER_START} INCREMENT BY 1"
    )
    # 回填已有群聊；私聊不占群号。顺序按创建时间，保证迁移后的号段连续可读。
    op.execute(
        "UPDATE chat_rooms SET room_number = nextval('chat_room_number_seq') "
        "WHERE type <> 'direct' AND room_number IS NULL"
    )
    op.create_index(
        "uq_chat_rooms_room_number", "chat_rooms", ["room_number"], unique=True
    )


def downgrade() -> None:
    op.drop_index("uq_chat_rooms_room_number", table_name="chat_rooms")
    op.execute("DROP SEQUENCE IF EXISTS chat_room_number_seq")
    op.drop_column("chat_rooms", "room_number")
    op.drop_column("chat_rooms", "mute_all")
    op.drop_column("chat_rooms", "announcement_author_id")
    op.drop_column("chat_rooms", "announcement_updated_at")
    op.drop_column("chat_rooms", "announcement")
