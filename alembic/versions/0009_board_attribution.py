"""板块归属：qa / projects / exam 挂板块（board_id）。

三张表都加**可空** ``board_id``：存量行没有板块可归属，置 NOT NULL 会让迁移在有数据的
库上直接失败；可空同时表达「尚未归属」这个合法状态（板块广场上线前的旧内容）。

外键统一指向 ``boards.id`` 且**不级联删除**：板块停用走 ``boards.status='inactive'``，
物理删板块会把内容一起带走，与 content_items.board_id 的既有口径一致。
"""

import sqlalchemy as sa
from alembic import op

revision = "0009_board_attribution"
down_revision = "0008_post_embeddings"
branch_labels = None
depends_on = None

#: (表名, 索引名) —— 索引供「按板块筛列表」与 feed 的 board_ids 过滤使用。
_TABLES: tuple[tuple[str, str], ...] = (
    ("qa_questions", "ix_qa_questions_board_id"),
    ("projects", "ix_projects_board_id"),
    ("project_applications", "ix_project_applications_board_id"),
    ("exams", "ix_exams_board_id"),
)


def upgrade() -> None:
    for table, index in _TABLES:
        op.add_column(table, sa.Column("board_id", sa.Uuid(), nullable=True))
        op.create_foreign_key(
            f"fk_{table}_board_id", table, "boards", ["board_id"], ["id"]
        )
        op.create_index(index, table, ["board_id"], unique=False)


def downgrade() -> None:
    for table, index in reversed(_TABLES):
        op.drop_index(index, table_name=table)
        op.drop_constraint(f"fk_{table}_board_id", table, type_="foreignkey")
        op.drop_column(table, "board_id")
