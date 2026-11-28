"""accounts domain: boards / statuses / credits / action logs / punishments /
affiliations / contacts / connections / NFC tags

Revision ID: 0006_accounts
Revises: 0005_surveys

桌面端账户增强页的 ``/stargate`` 兼容面存储。``account_id`` 一律裸 uuid（auth 域权威，
不建跨库 FK）；从属结果到咒语是域内 FK。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006_accounts"
down_revision: str | Sequence[str] | None = "0005_surveys"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID7 = sa.text("public.uuid_generate_v7()")
_JSON = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "account_boards",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("items", _JSON, nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id"),
    )

    op.create_table(
        "account_statuses",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("attitude", sa.Integer(), nullable=False),
        sa.Column("type", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(length=200), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=True),
        sa.Column("icon_id", sa.Uuid(), nullable=True),
        sa.Column("background_id", sa.Uuid(), nullable=True),
        sa.Column("meta", _JSON, nullable=True),
        sa.Column("cleared_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", name="uq_account_statuses_user"),
    )

    op.create_table(
        "account_social_credit_records",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("delta", sa.Float(), nullable=False),
        sa.Column("reason_type", sa.String(length=64), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column("expired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_social_credit_records_account",
        "account_social_credit_records",
        ["account_id"],
    )

    op.create_table(
        "account_action_logs",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(length=200), nullable=False),
        sa.Column("meta", _JSON, nullable=False, server_default="{}"),
        sa.Column("user_agent", sa.String(length=500), nullable=True),
        sa.Column("ip_address", sa.String(length=45), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_account_action_logs_account",
        "account_action_logs",
        ["account_id", "created_at"],
    )

    op.create_table(
        "account_punishments",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("creator_id", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("type", sa.Integer(), nullable=False),
        sa.Column("expired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("blocked_permissions", _JSON, nullable=True),
        sa.Column("social_credit_reduction", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_account_punishments_account",
        "account_punishments",
        ["account_id", "created_at"],
    )
    op.create_index(
        "ix_account_punishments_creator",
        "account_punishments",
        ["creator_id"],
    )

    op.create_table(
        "account_affiliation_spells",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("spell", sa.String(length=64), nullable=False),
        sa.Column("type", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("affected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("meta", _JSON, nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("spell", name="uq_affiliation_spells_spell"),
    )
    op.create_index(
        "ix_affiliation_spells_account",
        "account_affiliation_spells",
        ["account_id"],
    )

    op.create_table(
        "account_affiliation_results",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("resource_identifier", sa.String(length=200), nullable=False),
        sa.Column("spell_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["spell_id"], ["account_affiliation_spells.id"]
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_affiliation_results_spell",
        "account_affiliation_results",
        ["spell_id"],
    )

    op.create_table(
        "account_contacts",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("type", sa.Integer(), nullable=False),
        sa.Column("content", sa.String(length=300), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_primary", sa.Boolean(), nullable=False),
        sa.Column("is_public", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_account_contacts_account", "account_contacts", ["account_id"]
    )

    op.create_table(
        "account_connections",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("provided_identifier", sa.String(length=200), nullable=False),
        sa.Column("is_public", sa.Boolean(), nullable=False),
        sa.Column("meta", _JSON, nullable=False, server_default="{}"),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_account_connections_account",
        "account_connections",
        ["account_id"],
    )

    op.create_table(
        "account_nfc_tags",
        sa.Column("id", sa.Uuid(), server_default=_UUID7, nullable=False),
        sa.Column("uid", sa.String(length=64), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=True),
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_locked", sa.Boolean(), nullable=False),
        sa.Column("is_encrypted", sa.Boolean(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("uid", name="uq_account_nfc_tags_uid"),
    )
    op.create_index(
        "ix_account_nfc_tags_owner", "account_nfc_tags", ["owner_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_account_nfc_tags_owner", table_name="account_nfc_tags")
    op.drop_table("account_nfc_tags")
    op.drop_index(
        "ix_account_connections_account", table_name="account_connections"
    )
    op.drop_table("account_connections")
    op.drop_index("ix_account_contacts_account", table_name="account_contacts")
    op.drop_table("account_contacts")
    op.drop_index(
        "ix_affiliation_results_spell",
        table_name="account_affiliation_results",
    )
    op.drop_table("account_affiliation_results")
    op.drop_index(
        "ix_affiliation_spells_account",
        table_name="account_affiliation_spells",
    )
    op.drop_table("account_affiliation_spells")
    op.drop_index(
        "ix_account_punishments_creator", table_name="account_punishments"
    )
    op.drop_index(
        "ix_account_punishments_account", table_name="account_punishments"
    )
    op.drop_table("account_punishments")
    op.drop_index(
        "ix_account_action_logs_account", table_name="account_action_logs"
    )
    op.drop_table("account_action_logs")
    op.drop_index(
        "ix_social_credit_records_account",
        table_name="account_social_credit_records",
    )
    op.drop_table("account_social_credit_records")
    op.drop_table("account_statuses")
    op.drop_table("account_boards")
