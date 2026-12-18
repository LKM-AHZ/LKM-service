"""Contact proof upgrade, semantic embeddings and stable ranked feed pages."""

import sqlalchemy as sa
from alembic import op

revision = "0008_post_embeddings"
down_revision = "0007_remaining_backend_features"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Legacy business contacts could be marked verified without a proof.
    op.execute("UPDATE account_contacts SET verified_at = NULL, is_primary = FALSE")
    op.create_table(
        "post_embeddings",
        sa.Column(
            "post_id",
            sa.Uuid(),
            sa.ForeignKey("posts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("model_key", sa.String(64), primary_key=True),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("vector", sa.JSON(), nullable=False),
    )

    op.create_table(
        "feed_ranking_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("viewer_id", sa.Uuid(), nullable=True),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_feed_ranking_snapshots_expires_at", "feed_ranking_snapshots", ["expires_at"]
    )
    # Rebuild the old materialized ordering from the newly authoritative publication anchors.
    op.execute(
        "UPDATE feed_items AS f SET created_at = COALESCE(c.published_at, c.created_at) FROM content_items AS c WHERE f.source_id = c.id AND f.item_type IN ('discussion', 'blog')"
    )
    op.execute(
        "UPDATE feed_items AS f SET created_at = COALESCE(c.published_at, c.created_at) FROM column_posts AS c WHERE f.source_id = c.id AND f.item_type = 'column'"
    )
    op.execute(
        "UPDATE feed_items AS f SET created_at = COALESCE(c.published, c.created_at) FROM articles AS c WHERE f.source_id = c.id AND f.item_type = 'article'"
    )
    op.execute(
        "UPDATE feed_fanout_state SET last_created_at = '1970-01-01T00:00:00+00:00', last_id = NULL WHERE source IN ('discussion', 'blog', 'column')"
    )


def downgrade() -> None:
    op.drop_table("feed_ranking_snapshots")
    op.drop_table("post_embeddings")
