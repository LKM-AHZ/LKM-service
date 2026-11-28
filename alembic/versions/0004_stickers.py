"""stickers domain: sticker_packs / stickers / sticker_owns

Revision ID: 0004_stickers
Revises: 0003_posts

Solar SnSticker 体系在 LKM 的落地：发布者贴纸包、包内贴纸与账号拥有权。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_stickers"
down_revision: str | Sequence[str] | None = "0003_posts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID7 = sa.text("public.uuid_generate_v7()")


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
        "sticker_packs",
        sa.Column(
            "id", sa.Uuid(), server_default=_UUID7, nullable=False
        ),
        sa.Column("publisher_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("prefix", sa.String(length=32), nullable=False),
        sa.Column("icon_id", sa.Uuid(), nullable=True),
        *_timestamps(soft_delete=True),
        sa.ForeignKeyConstraint(["publisher_id"], ["publishers.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("prefix", name="uq_sticker_packs_prefix"),
    )
    op.create_index(
        "ix_sticker_packs_publisher", "sticker_packs", ["publisher_id"]
    )

    op.create_table(
        "stickers",
        sa.Column(
            "id", sa.Uuid(), server_default=_UUID7, nullable=False
        ),
        sa.Column("pack_id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=True),
        sa.Column("image_id", sa.Uuid(), nullable=False),
        sa.Column("order", sa.Integer(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("mode", sa.Integer(), nullable=False),
        *_timestamps(soft_delete=True),
        sa.ForeignKeyConstraint(["pack_id"], ["sticker_packs.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("pack_id", "slug", name="uq_stickers_pack_slug"),
    )
    op.create_index("ix_stickers_pack", "stickers", ["pack_id"])

    op.create_table(
        "sticker_owns",
        sa.Column(
            "id", sa.Uuid(), server_default=_UUID7, nullable=False
        ),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("pack_id", sa.Uuid(), nullable=False),
        sa.Column("order", sa.Integer(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(["pack_id"], ["sticker_packs.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "account_id", "pack_id", name="uq_sticker_owns_slot"
        ),
    )
    op.create_index(
        "ix_sticker_owns_account", "sticker_owns", ["account_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_sticker_owns_account", table_name="sticker_owns")
    op.drop_table("sticker_owns")
    op.drop_index("ix_stickers_pack", table_name="stickers")
    op.drop_table("stickers")
    op.drop_index("ix_sticker_packs_publisher", table_name="sticker_packs")
    op.drop_table("sticker_packs")
