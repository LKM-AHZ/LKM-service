"""posts domain: posts / reactions / bookmarks / boosts / collections / featured

Revision ID: 0003_posts
Revises: 0002_publisher

Solar SnPost 体系在 LKM 的落地：帖子（含回复/转发/链）、反应、收藏、转发记录、
发布者合集、首页精选、分类字典与分类/标签/合订订阅。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0003_posts"
down_revision: str | Sequence[str] | None = "0002_publisher"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID7 = sa.text("public.uuid_generate_v7()")


def _id_column() -> sa.Column:
    return sa.Column(
        "id", sa.Uuid(), server_default=_UUID7, nullable=False
    )


def _timestamps(*, soft_delete: bool = False) -> list[sa.Column]:
    columns = [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]
    if soft_delete:
        columns.append(
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True)
        )
    return columns


def upgrade() -> None:
    op.create_table(
        "posts",
        _id_column(),
        sa.Column("publisher_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=True),
        sa.Column("description", sa.String(length=1000), nullable=True),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("language", sa.String(length=16), nullable=True),
        sa.Column("slug", sa.String(length=200), nullable=True),
        sa.Column("type", sa.Integer(), nullable=False),
        sa.Column("visibility", sa.Integer(), nullable=False),
        sa.Column("meta", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "embed_view",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "attachments",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "tags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "categories",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column("replied_post_id", sa.Uuid(), nullable=True),
        sa.Column("threaded_post_id", sa.Uuid(), nullable=True),
        sa.Column("forwarded_post_id", sa.Uuid(), nullable=True),
        sa.Column("chained_post_id", sa.Uuid(), nullable=True),
        sa.Column("pin_mode", sa.Integer(), nullable=True),
        sa.Column("pinned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("drafted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("views_unique", sa.Integer(), nullable=False),
        sa.Column("views_total", sa.Integer(), nullable=False),
        *_timestamps(soft_delete=True),
        sa.ForeignKeyConstraint(["publisher_id"], ["publishers.id"]),
        sa.ForeignKeyConstraint(["replied_post_id"], ["posts.id"]),
        sa.ForeignKeyConstraint(["threaded_post_id"], ["posts.id"]),
        sa.ForeignKeyConstraint(["forwarded_post_id"], ["posts.id"]),
        sa.ForeignKeyConstraint(["chained_post_id"], ["posts.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_posts_publisher_created", "posts", ["publisher_id", "created_at"]
    )
    op.create_index("ix_posts_replied", "posts", ["replied_post_id"])
    op.create_index(
        "ix_posts_account_created", "posts", ["account_id", "created_at"]
    )

    op.create_table(
        "post_reactions",
        _id_column(),
        sa.Column("post_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("attitude", sa.Integer(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(["post_id"], ["posts.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "post_id", "account_id", "symbol", name="uq_post_reactions_slot"
        ),
    )
    op.create_index("ix_post_reactions_post", "post_reactions", ["post_id"])

    op.create_table(
        "post_bookmarks",
        _id_column(),
        sa.Column("post_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["post_id"], ["posts.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "post_id", "account_id", name="uq_post_bookmarks_slot"
        ),
    )
    op.create_index(
        "ix_post_bookmarks_account", "post_bookmarks", ["account_id"]
    )

    op.create_table(
        "post_boosts",
        _id_column(),
        sa.Column("post_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("boosted_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["post_id"], ["posts.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("post_id", "account_id", name="uq_post_boosts_slot"),
    )
    op.create_index("ix_post_boosts_post", "post_boosts", ["post_id"])

    op.create_table(
        "post_collections",
        _id_column(),
        sa.Column("publisher_id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=True),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("icon_id", sa.Uuid(), nullable=True),
        sa.Column("background_id", sa.Uuid(), nullable=True),
        *_timestamps(soft_delete=True),
        sa.ForeignKeyConstraint(["publisher_id"], ["publishers.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "publisher_id", "slug", name="uq_post_collections_slug"
        ),
    )

    op.create_table(
        "post_collection_items",
        _id_column(),
        sa.Column("collection_id", sa.Uuid(), nullable=False),
        sa.Column("post_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["collection_id"], ["post_collections.id"]
        ),
        sa.ForeignKeyConstraint(["post_id"], ["posts.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "collection_id", "post_id", name="uq_post_collection_items_slot"
        ),
    )
    op.create_index(
        "ix_post_collection_items_collection",
        "post_collection_items",
        ["collection_id"],
    )

    op.create_table(
        "post_featured",
        _id_column(),
        sa.Column("post_id", sa.Uuid(), nullable=False),
        sa.Column("featured_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("social_credits", sa.Integer(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(["post_id"], ["posts.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("post_id", name="uq_post_featured_post"),
    )

    op.create_table(
        "post_categories",
        _id_column(),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug", name="uq_post_categories_slug"),
    )

    op.create_table(
        "post_subscriptions",
        _id_column(),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("target_id", sa.String(length=100), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "account_id", "kind", "target_id", name="uq_post_subscriptions_slot"
        ),
    )
    op.create_index(
        "ix_post_subscriptions_account", "post_subscriptions", ["account_id"]
    )


def downgrade() -> None:
    op.drop_index(
        "ix_post_subscriptions_account", table_name="post_subscriptions"
    )
    op.drop_table("post_subscriptions")
    op.drop_table("post_categories")
    op.drop_table("post_featured")
    op.drop_index(
        "ix_post_collection_items_collection",
        table_name="post_collection_items",
    )
    op.drop_table("post_collection_items")
    op.drop_table("post_collections")
    op.drop_index("ix_post_boosts_post", table_name="post_boosts")
    op.drop_table("post_boosts")
    op.drop_index("ix_post_bookmarks_account", table_name="post_bookmarks")
    op.drop_table("post_bookmarks")
    op.drop_index("ix_post_reactions_post", table_name="post_reactions")
    op.drop_table("post_reactions")
    op.drop_index("ix_posts_account_created", table_name="posts")
    op.drop_index("ix_posts_replied", table_name="posts")
    op.drop_index("ix_posts_publisher_created", table_name="posts")
    op.drop_table("posts")
