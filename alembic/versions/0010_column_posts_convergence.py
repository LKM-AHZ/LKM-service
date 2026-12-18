"""专栏连载双轨收敛：column_posts 存量回填进 content_items 并删表。

收敛前专栏连载存在两套互不可见的存储：

* A 轨 ``column_posts``（``POST /content/columns/{id}/posts``、GraphQL ``columnPosts``、
  feed 的 ``column`` 源）；
* B 轨 ``content_items WHERE content_type='column_post'``（``POST /content/items``、
  ``contentItems`` GraphQL、评论/点赞/收藏/订阅/检索只认这张表）。

本迁移把 A 轨整体并入 B 轨，``content_items`` 成为唯一权威存储：

* 保留 ``column_posts.id`` 原值作为 ``content_items.id`` —— ``feed_items.source_id``
  与已发出的外链/通知都按这个 id 指向连载，换 id 会让物化时间线整段失效；
* ``content_items.board_id`` NOT NULL 而 ``columns.board_id`` 可空：未挂板块的专栏
  的连载统一归到兜底板块 ``columns``（仅在确有这类连载时创建）；
* ``column_posts.status`` 只有 draft/published/archived：archived 映射为 draft
  （两者都不在公开读口暴露，且 draft 是 ``content_items`` 里可再发布的合法状态）。
"""

import sqlalchemy as sa
from alembic import op

revision = "0010_column_posts_convergence"
down_revision = "0009_board_attribution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 兜底板块只在「存在未挂板块专栏的连载」时创建，避免空库/已全部归属时多出一行板块。
    op.execute(
        """
        INSERT INTO boards (
            id, slug, title, description, owner_id, parent_id, status,
            require_certified, daily_post_limit, is_public, features, version,
            created_at, updated_at
        )
        SELECT
            public.uuid_generate_v7(), 'columns', '专栏', '专栏连载', NULL, NULL,
            'active', FALSE, 0, TRUE, '{}'::jsonb, 1, now(), now()
        WHERE EXISTS (
            SELECT 1
            FROM column_posts cp
            JOIN columns c ON c.id = cp.column_id
            WHERE c.board_id IS NULL
        )
        ON CONFLICT (slug) DO NOTHING
        """
    )
    # 存量回填：id 原样保留；excerpt 取正文前 500 字（content_items.excerpt 上限 500）。
    op.execute(
        """
        INSERT INTO content_items (
            id, content_type, board_id, author_id, publisher, department, column_id,
            qa_question_id, slug, title, excerpt, content, summary, cover, keywords,
            lang, tags, status, is_pinned, is_featured, view_count, like_count,
            comment_count, bookmark_count, forward_count, counts_reconciled_at,
            version, created_at, updated_at, published_at
        )
        SELECT
            cp.id, 'column_post', COALESCE(c.board_id, fb.id), cp.author_id, NULL, NULL,
            cp.column_id, NULL, NULL, cp.title, left(cp.content, 500), cp.content,
            cp.summary, cp.cover_image, NULL, NULL, '[]',
            CASE cp.status
                WHEN 'published' THEN 'published'
                WHEN 'draft' THEN 'draft'
                ELSE 'draft'
            END,
            FALSE, FALSE, cp.view_count, cp.like_count, cp.comment_count, 0, 0, NULL,
            1, cp.created_at, cp.updated_at, cp.published_at
        FROM column_posts cp
        JOIN columns c ON c.id = cp.column_id
        LEFT JOIN boards fb ON fb.slug = 'columns'
        ON CONFLICT (id) DO NOTHING
        """
    )
    op.drop_table("column_posts")


def downgrade() -> None:
    op.create_table(
        "column_posts",
        sa.Column("column_id", sa.Uuid(), nullable=False),
        sa.Column("author_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("summary", sa.String(length=300), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("cover_image", sa.Text(), nullable=True),
        sa.Column("view_count", sa.Integer(), nullable=False),
        sa.Column("like_count", sa.Integer(), nullable=False),
        sa.Column("comment_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("public.uuid_generate_v7()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["column_id"], ["columns.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.execute(
        """
        INSERT INTO column_posts (
            id, column_id, author_id, title, summary, content, status, cover_image,
            view_count, like_count, comment_count, created_at, updated_at, published_at
        )
        SELECT
            id, column_id, author_id, title, summary, content,
            CASE status
                WHEN 'published' THEN 'published'
                WHEN 'draft' THEN 'draft'
                ELSE 'archived'
            END,
            cover, view_count, like_count, comment_count,
            created_at, updated_at, published_at
        FROM content_items
        WHERE content_type = 'column_post'
          AND column_id IS NOT NULL
          AND author_id IS NOT NULL
        ON CONFLICT (id) DO NOTHING
        """
    )
    op.execute("DELETE FROM content_items WHERE content_type = 'column_post'")
    op.execute(
        """
        DELETE FROM boards
        WHERE slug = 'columns'
          AND NOT EXISTS (SELECT 1 FROM columns WHERE columns.board_id = boards.id)
        """
    )
