"""surveys domain: surveys / survey_answers

Revision ID: 0005_surveys
Revises: 0004_stickers

Solar SnSurvey 体系在 LKM 的落地：发布者问卷与账号作答（问答内容存 JSONB）。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0005_surveys"
down_revision: str | Sequence[str] | None = "0004_stickers"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID7 = sa.text("public.uuid_generate_v7()")


def upgrade() -> None:
    op.create_table(
        "surveys",
        sa.Column(
            "id", sa.Uuid(), server_default=_UUID7, nullable=False
        ),
        sa.Column("publisher_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.Integer(), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notify_subscribers", sa.Boolean(), nullable=False),
        sa.Column("is_anonymous", sa.Boolean(), nullable=False),
        sa.Column("hide_results", sa.Boolean(), nullable=False),
        sa.Column(
            "questions",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "attachments",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["publisher_id"], ["publishers.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_surveys_publisher_created",
        "surveys",
        ["publisher_id", "created_at"],
    )
    op.create_index(
        "ix_surveys_account_created", "surveys", ["account_id", "created_at"]
    )

    op.create_table(
        "survey_answers",
        sa.Column(
            "id", sa.Uuid(), server_default=_UUID7, nullable=False
        ),
        sa.Column("survey_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column(
            "answer",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="{}",
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["survey_id"], ["surveys.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "survey_id", "account_id", name="uq_survey_answers_slot"
        ),
    )
    op.create_index(
        "ix_survey_answers_survey", "survey_answers", ["survey_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_survey_answers_survey", table_name="survey_answers")
    op.drop_table("survey_answers")
    op.drop_index("ix_surveys_account_created", table_name="surveys")
    op.drop_index("ix_surveys_publisher_created", table_name="surveys")
    op.drop_table("surveys")
