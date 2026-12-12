"""PostgreSQL blog revisions; retire repository metadata without deleting files.

Revision ID: 0007_blog_postgres
Revises: 0006_chat_realtime
"""

import sqlalchemy as sa
from alembic import op

revision = "0007_blog_postgres"
down_revision = "0006_chat_realtime"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # create_all installations may already have the new schema. A schema change
    # from the old application still requires this explicit migration.
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'blog_series' AND column_name = 'repo_name'
            ) THEN
                ALTER TABLE blog_series RENAME COLUMN repo_name TO slug;
            END IF;
            IF EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conrelid = 'blog_series'::regclass
                  AND conname = 'blog_series_repo_name_key'
            ) THEN
                ALTER TABLE blog_series RENAME CONSTRAINT
                    blog_series_repo_name_key TO uq_blog_series_slug;
            END IF;
        END $$
    """)
    op.create_table(
        "blog_content_revisions",
        sa.Column("content_id", sa.Uuid(),
                  sa.ForeignKey("blog_content.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sha3", sa.String(128)),
        sa.Column("author_id", sa.Uuid()),
        sa.Column("message", sa.String(1000)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    # Preserve the exact current version. Earlier snapshots cannot be inferred
    # from a counter and must not be fabricated from repository HEAD.
    op.execute("""
        INSERT INTO blog_content_revisions
            (content_id, version, content, sha3, author_id, message, created_at)
        SELECT id, version, content, sha3, NULL,
               'PostgreSQL baseline', updated_at
        FROM blog_content
        ON CONFLICT (content_id, version) DO NOTHING
    """)
    op.execute("DROP TABLE IF EXISTS blog_repo_quarantine")


def downgrade() -> None:
    # Schema downgrade discards the new revision history. Operators must back up
    # PG first; old repository files are not recreated or synchronized here.
    op.drop_table("blog_content_revisions")
    op.execute("ALTER TABLE blog_series RENAME COLUMN slug TO repo_name")
    op.execute("""ALTER TABLE blog_series RENAME CONSTRAINT
               uq_blog_series_slug TO blog_series_repo_name_key""")
    op.create_table(
        "blog_repo_quarantine",
        sa.Column("repo_name", sa.String(120), nullable=False),
        sa.Column("src_dir", sa.String(500), nullable=False),
        sa.Column("quarantined_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), primary_key=True,
                  server_default=sa.text("public.uuid_generate_v7()")),
        sa.UniqueConstraint("repo_name", name="uq_blog_repo_quarantine_repo_name"),
    )
