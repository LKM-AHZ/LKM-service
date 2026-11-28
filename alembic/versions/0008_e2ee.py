"""e2ee domain: MLS devices / key packages / groups / envelopes / reshare

Revision ID: 0008_e2ee
Revises: 0007_activity

只保存控制面元数据与不透明密文；服务端不持有群密钥或明文。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0008_e2ee"
down_revision: str | Sequence[str] | None = "0007_activity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID7 = sa.text("public.uuid_generate_v7()")
_JSON = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "e2ee_devices",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.String(length=128), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "account_id", "device_id", name="uq_e2ee_devices_account_device"
        ),
    )

    op.create_table(
        "e2ee_key_packages",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.String(length=128), nullable=False),
        sa.Column("key_package", sa.Text(), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_e2ee_key_packages_device",
        "e2ee_key_packages",
        ["account_id", "device_id", "consumed_at"],
    )

    op.create_table(
        "e2ee_groups",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("group_id", sa.String(length=200), nullable=False),
        sa.Column("chat_room_id", sa.String(length=64), nullable=True),
        sa.Column("bootstrap_device_id", sa.String(length=128), nullable=True),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("state_version", sa.Integer(), nullable=False),
        sa.Column("group_info", sa.Text(), nullable=True),
        sa.Column("ratchet_tree", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("group_id", name="uq_e2ee_groups_group_id"),
    )

    op.create_table(
        "e2ee_group_devices",
        sa.Column("group_id", sa.String(length=200), nullable=False),
        sa.Column("device_id", sa.String(length=128), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("group_id", "device_id"),
    )
    op.create_index(
        "ix_e2ee_group_devices_account",
        "e2ee_group_devices",
        ["account_id"],
    )

    op.create_table(
        "e2ee_envelopes",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("group_id", sa.String(length=200), nullable=False),
        sa.Column("recipient_account_id", sa.Uuid(), nullable=False),
        sa.Column("recipient_device_id", sa.String(length=128), nullable=False),
        sa.Column("type", sa.Integer(), nullable=False),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("header", sa.Text(), nullable=True),
        sa.Column("meta", _JSON, nullable=True),
        sa.Column("client_message_id", sa.String(length=128), nullable=True),
        sa.Column("acked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_e2ee_envelopes_pending",
        "e2ee_envelopes",
        ["recipient_device_id", "acked_at"],
    )

    op.create_table(
        "e2ee_reshare_required",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("group_id", sa.String(length=200), nullable=False),
        sa.Column("reason", sa.String(length=100), nullable=True),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("account_id", "group_id"),
    )


def downgrade() -> None:
    op.drop_table("e2ee_reshare_required")
    op.drop_index(
        "ix_e2ee_envelopes_pending", table_name="e2ee_envelopes"
    )
    op.drop_table("e2ee_envelopes")
    op.drop_index(
        "ix_e2ee_group_devices_account", table_name="e2ee_group_devices"
    )
    op.drop_table("e2ee_group_devices")
    op.drop_table("e2ee_groups")
    op.drop_index(
        "ix_e2ee_key_packages_device", table_name="e2ee_key_packages"
    )
    op.drop_table("e2ee_key_packages")
    op.drop_table("e2ee_devices")
