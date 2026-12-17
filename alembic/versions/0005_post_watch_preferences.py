"""Persist per-account post watch notification filters."""

import sqlalchemy as sa
from alembic import op

revision = "0005_post_watch_preferences"
down_revision = "0004_chat_file_retention"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "post_watch_preferences",
        sa.Column("account_id", sa.Uuid(), primary_key=True),
        sa.Column("source", sa.String(16), primary_key=True),
        *(sa.Column(f"notify_{event}", sa.Boolean(), nullable=False)
          for event in ("reactions", "replies", "chains", "forwards", "edits")),
    )


def downgrade() -> None:
    op.drop_table("post_watch_preferences")
