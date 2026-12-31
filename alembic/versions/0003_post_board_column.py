"""帖子支持关联板块与共创专栏。

Revision ID: 0003_post_board_column
Revises: 0002_organizations

- ``posts`` 新增可空 ``board_id``（关联板块，指向 content 域 ``boards.id``）
  与 ``column_id``（共创专栏，指向 ``columns.id``）。
- 编辑器在发帖/写文章时可声明归属板块或专栏；两列均可空（不关联）。
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_post_board_column"
down_revision: str | Sequence[str] | None = "0002_organizations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("posts", sa.Column("board_id", sa.Uuid(), nullable=True))
    op.add_column("posts", sa.Column("column_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "posts_board_id_fkey", "posts", "boards", ["board_id"], ["id"]
    )
    op.create_foreign_key(
        "posts_column_id_fkey", "posts", "columns", ["column_id"], ["id"]
    )


def downgrade() -> None:
    op.drop_constraint("posts_column_id_fkey", "posts", type_="foreignkey")
    op.drop_constraint("posts_board_id_fkey", "posts", type_="foreignkey")
    op.drop_column("posts", "column_id")
    op.drop_column("posts", "board_id")
