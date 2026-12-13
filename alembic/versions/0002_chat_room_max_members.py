"""chat_rooms.max_members：群成员上限（默认 3000）。

Revision ID: 0002_chat_room_max_members
Revises: 0001_initial

入群与拉人都要在房间行锁内按此值校验，防止并发超卖。单房间可单独放宽。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002_chat_room_max_members"
down_revision: str | Sequence[str] | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_MAX_MEMBERS = 3000


def upgrade() -> None:
    op.add_column(
        "chat_rooms",
        sa.Column(
            "max_members",
            sa.Integer(),
            nullable=False,
            server_default=sa.text(str(DEFAULT_MAX_MEMBERS)),
        ),
    )


def downgrade() -> None:
    op.drop_column("chat_rooms", "max_members")
