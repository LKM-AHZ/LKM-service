"""activity domain: presence sessions / scrobbles / collections / catalog /
reviews / bangumi

Revision ID: 0007_activity
Revises: 0006_accounts

桌面 ``/pulsar/*`` 兼容面的存储。``account_id`` 为 auth 域裸 uuid；目录条目本地维护，
``catalog_id`` 引用保持字符串（桌面可能传外部标识）。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007_activity"
down_revision: str | Sequence[str] | None = "0006_accounts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID7 = sa.text("public.uuid_generate_v7()")
_JSON = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "activity_catalog_items",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("domain", sa.String(length=32), nullable=False),
        sa.Column("slug", sa.String(length=200), nullable=True),
        sa.Column("urn", sa.String(length=300), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("provider_key", sa.String(length=200), nullable=True),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("subtitle", sa.String(length=300), nullable=True),
        sa.Column("caption", sa.String(length=300), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("artwork_url", sa.String(length=1000), nullable=True),
        sa.Column("banner_url", sa.String(length=1000), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=False),
        sa.Column("release_date", sa.String(length=40), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_activity_catalog_domain", "activity_catalog_items", ["domain"]
    )
    op.create_index(
        "ix_activity_catalog_provider",
        "activity_catalog_items",
        ["provider", "provider_key"],
    )

    op.create_table(
        "activity_sessions",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("domain", sa.String(length=32), nullable=False),
        sa.Column("manual_id", sa.String(length=128), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("subtitle", sa.String(length=300), nullable=True),
        sa.Column("caption", sa.String(length=300), nullable=True),
        sa.Column("artwork_url", sa.String(length=1000), nullable=True),
        sa.Column("large_image", sa.String(length=1000), nullable=True),
        sa.Column("small_image", sa.String(length=1000), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=True),
        sa.Column("provider_key", sa.String(length=200), nullable=True),
        sa.Column("meta", _JSON, nullable=True),
        sa.Column("lease_minutes", sa.Integer(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("visibility", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("catalog_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_activity_sessions_account",
        "activity_sessions",
        ["account_id", "lease_expires_at"],
    )
    op.create_index(
        "ix_activity_sessions_manual",
        "activity_sessions",
        ["account_id", "manual_id"],
    )

    op.create_table(
        "activity_scrobbles",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("catalog_id", sa.String(length=64), nullable=True),
        sa.Column("domain", sa.String(length=32), nullable=False),
        sa.Column("client_name", sa.String(length=100), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("subtitle", sa.String(length=300), nullable=True),
        sa.Column("caption", sa.String(length=300), nullable=True),
        sa.Column("artwork_url", sa.String(length=1000), nullable=True),
        sa.Column("listened_seconds", sa.Integer(), nullable=False),
        sa.Column("duration_seconds", sa.Integer(), nullable=False),
        sa.Column("played_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("meta", _JSON, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_activity_scrobbles_account",
        "activity_scrobbles",
        ["account_id", "played_at"],
    )

    op.create_table(
        "activity_collections",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("domain", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_public", sa.Boolean(), nullable=False),
        sa.Column("artwork_url", sa.String(length=1000), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_activity_collections_account",
        "activity_collections",
        ["account_id", "domain"],
    )

    op.create_table(
        "activity_collection_items",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("collection_id", sa.Uuid(), nullable=False),
        sa.Column("catalog_id", sa.String(length=64), nullable=True),
        sa.Column("title", sa.String(length=300), nullable=True),
        sa.Column("subtitle", sa.String(length=300), nullable=True),
        sa.Column("artwork_url", sa.String(length=1000), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("rating", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=True),
        sa.Column("progress", sa.Integer(), nullable=True),
        sa.Column("volume_progress", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["collection_id"], ["activity_collections.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_activity_collection_items_collection",
        "activity_collection_items",
        ["collection_id"],
    )

    op.create_table(
        "activity_reviews",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("catalog_id", sa.String(length=64), nullable=False),
        sa.Column("rating", sa.Integer(), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "account_id",
            "catalog_id",
            name="uq_activity_reviews_account_catalog",
        ),
    )

    op.create_table(
        "activity_bangumi_connections",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("linked", sa.Boolean(), nullable=False),
        sa.Column("sync_enabled", sa.Boolean(), nullable=False),
        sa.Column("conflict_policy", sa.String(length=32), nullable=False),
        sa.Column("remote_user_id", sa.String(length=100), nullable=True),
        sa.Column("remote_username", sa.String(length=100), nullable=True),
        sa.Column("nickname", sa.String(length=100), nullable=True),
        sa.Column("avatar_url", sa.String(length=1000), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("linked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("account_id"),
    )


def downgrade() -> None:
    op.drop_table("activity_bangumi_connections")
    op.drop_table("activity_reviews")
    op.drop_index(
        "ix_activity_collection_items_collection",
        table_name="activity_collection_items",
    )
    op.drop_table("activity_collection_items")
    op.drop_index(
        "ix_activity_collections_account", table_name="activity_collections"
    )
    op.drop_table("activity_collections")
    op.drop_index(
        "ix_activity_scrobbles_account", table_name="activity_scrobbles"
    )
    op.drop_table("activity_scrobbles")
    op.drop_index(
        "ix_activity_sessions_manual", table_name="activity_sessions"
    )
    op.drop_index(
        "ix_activity_sessions_account", table_name="activity_sessions"
    )
    op.drop_table("activity_sessions")
    op.drop_index(
        "ix_activity_catalog_provider", table_name="activity_catalog_items"
    )
    op.drop_index(
        "ix_activity_catalog_domain", table_name="activity_catalog_items"
    )
    op.drop_table("activity_catalog_items")
