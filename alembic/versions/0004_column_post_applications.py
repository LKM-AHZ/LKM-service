"""文章投稿申请表：columnMode=apply 的落库与主理人审核。

- ``column_post_applications``：作者把帖子投给共创专栏，pending 期间不挂专栏，
  主理人审核通过时由 columns 域服务把 ``posts.column_id`` 写上。
- 同一帖子仅一条 pending 投稿（部分唯一索引），重复提交转为改投/更新说明。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import app.db.base

# revision identifiers, used by Alembic.
revision: str = "0004_column_post_applications"
down_revision: str | Sequence[str] | None = "0003_post_board_column"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "column_post_applications",
        sa.Column("column_id", sa.Uuid(), nullable=False),
        sa.Column("post_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("reviewer_id", sa.Uuid(), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column(
            "created_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "reviewed_at", app.db.base.UTCDateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("public.uuid_generate_v7()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["column_id"], ["columns.id"]),
        sa.ForeignKeyConstraint(["post_id"], ["posts.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_column_post_applications_column_status",
        "column_post_applications",
        ["column_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_column_post_applications_account_status",
        "column_post_applications",
        ["account_id", "status"],
        unique=False,
    )
    op.create_index(
        "uq_column_post_applications_pending_post",
        "column_post_applications",
        ["post_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_column_post_applications_pending_post",
        table_name="column_post_applications",
    )
    op.drop_index(
        "ix_column_post_applications_account_status",
        table_name="column_post_applications",
    )
    op.drop_index(
        "ix_column_post_applications_column_status",
        table_name="column_post_applications",
    )
    op.drop_table("column_post_applications")
