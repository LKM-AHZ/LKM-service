"""develop board widgets + discovery signals

Revision ID: 0010_develop_discovery
Revises: 0009_chat_rooms

桌面「账号看板小组件」需要应用目录（只读），「探索画像/发现反馈」需要按账号累计
的兴趣与屏蔽信号。两者都没有现成数据源，各自建表承接。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010_develop_discovery"
down_revision: str | Sequence[str] | None = "0009_chat_rooms"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID7 = sa.text("public.uuid_generate_v7()")


def upgrade() -> None:
    op.create_table(
        "develop_apps",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("picture_id", sa.Uuid(), nullable=True),
        sa.Column("board_widgets", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug", name="uq_develop_apps_slug"),
    )

    op.create_table(
        "discovery_signals",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("reference_id", sa.String(length=100), nullable=False),
        sa.Column("label", sa.String(length=200), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("interaction_count", sa.Integer(), nullable=False),
        sa.Column("last_signal_type", sa.String(length=32), nullable=False),
        sa.Column("uninterested", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "account_id",
            "kind",
            "reference_id",
            name="uq_discovery_signals_slot",
        ),
    )
    op.create_index(
        "ix_discovery_signals_account", "discovery_signals", ["account_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_discovery_signals_account", table_name="discovery_signals")
    op.drop_table("discovery_signals")
    op.drop_table("develop_apps")
