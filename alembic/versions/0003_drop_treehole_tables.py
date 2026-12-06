"""drop treehole tables

Revision ID: 0003_drop_treehole_tables
Revises: 0002_account_security_preferences
Create Date: 2026-12-06

移除树洞域：匿名信件及其互动/私聊、漂流瓶、愿望与树洞举报表。
downgrade 按 0001_initial 的原定义重建，保持迁移链可逆。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_drop_treehole_tables"
down_revision: str | Sequence[str] | None = "0002_account_security_preferences"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("treehole_messages")
    op.drop_index(
        op.f("ix_treehole_reactions_owner_id"), table_name="treehole_reactions"
    )
    op.drop_table("treehole_reactions")
    op.drop_index(
        op.f("ix_treehole_conversations_replier_id"),
        table_name="treehole_conversations",
    )
    op.drop_index(
        op.f("ix_treehole_conversations_author_id"),
        table_name="treehole_conversations",
    )
    op.drop_table("treehole_conversations")
    op.drop_table("treehole_wish_lights")
    op.drop_index(op.f("ix_treehole_wishes_owner_id"), table_name="treehole_wishes")
    op.drop_table("treehole_wishes")
    op.drop_table("treehole_reports")
    op.drop_index("ix_treehole_letters_public", table_name="treehole_letters")
    op.drop_index(op.f("ix_treehole_letters_owner_id"), table_name="treehole_letters")
    op.drop_table("treehole_letters")
    op.drop_index(op.f("ix_treehole_bottles_owner_id"), table_name="treehole_bottles")
    op.drop_table("treehole_bottles")


def downgrade() -> None:
    op.create_table(
        "treehole_bottles",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=64), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("picked_by", sa.String(length=64), nullable=True),
        sa.Column("reply", sa.Text(), nullable=True),
        sa.Column("replied_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_treehole_bottles_owner_id"),
        "treehole_bottles",
        ["owner_id"],
        unique=False,
    )
    op.create_table(
        "treehole_letters",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=64), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("privacy", sa.String(length=16), nullable=False),
        sa.Column("codename", sa.String(length=80), nullable=False),
        sa.Column("moods", sa.JSON(), nullable=False),
        sa.Column("tags", sa.JSON(), nullable=False),
        sa.Column("sticker", sa.Text(), nullable=False),
        sa.Column("paper", sa.String(length=32), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("seal_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_treehole_letters_owner_id"),
        "treehole_letters",
        ["owner_id"],
        unique=False,
    )
    op.create_index(
        "ix_treehole_letters_public",
        "treehole_letters",
        ["privacy", "created_at"],
        unique=False,
    )
    op.create_table(
        "treehole_reports",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("reporter_id", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=16), nullable=False),
        sa.Column("target_id", sa.String(length=36), nullable=False),
        sa.Column("reason", sa.String(length=80), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("reporter_id", "target_type", "target_id"),
    )
    op.create_table(
        "treehole_wishes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=64), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("lights", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_treehole_wishes_owner_id"),
        "treehole_wishes",
        ["owner_id"],
        unique=False,
    )
    op.create_table(
        "treehole_wish_lights",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("wish_id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["wish_id"], ["treehole_wishes.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("wish_id", "owner_id"),
    )
    op.create_table(
        "treehole_conversations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("letter_id", sa.String(length=36), nullable=False),
        sa.Column("author_id", sa.String(length=64), nullable=False),
        sa.Column("replier_id", sa.String(length=64), nullable=False),
        sa.Column("replier_codename", sa.String(length=80), nullable=False),
        sa.Column("author_blocked", sa.Boolean(), nullable=False),
        sa.Column("replier_blocked", sa.Boolean(), nullable=False),
        sa.Column("author_hidden", sa.Boolean(), nullable=False),
        sa.Column("replier_hidden", sa.Boolean(), nullable=False),
        sa.Column("author_cleared_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replier_cleared_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["letter_id"], ["treehole_letters.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("letter_id", "replier_id"),
    )
    op.create_index(
        op.f("ix_treehole_conversations_author_id"),
        "treehole_conversations",
        ["author_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_treehole_conversations_replier_id"),
        "treehole_conversations",
        ["replier_id"],
        unique=False,
    )
    op.create_table(
        "treehole_reactions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=64), nullable=False),
        sa.Column("letter_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.ForeignKeyConstraint(
            ["letter_id"], ["treehole_letters.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "letter_id", "kind"),
    )
    op.create_index(
        op.f("ix_treehole_reactions_owner_id"),
        "treehole_reactions",
        ["owner_id"],
        unique=False,
    )
    op.create_table(
        "treehole_messages",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=False),
        sa.Column("sender_id", sa.String(length=64), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("recalled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["conversation_id"], ["treehole_conversations.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
