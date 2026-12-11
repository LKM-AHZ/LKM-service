"""drop legacy business role_permissions

Revision ID: 0005_drop_role_permissions
Revises: 0004_chat_message_pins
Create Date: 2026-12-11

权限点与角色授权已由 auth 库的 ``role_permissions`` 权威持有；业务库的旧表在
``scripts/migrate_rbac_to_auth.py`` 导入后不再被任何运行时路径读取。本迁移删除它。
上线顺序：先跑导入脚本，再发布/升级这一版。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005_drop_role_permissions"
down_revision: str | Sequence[str] | None = "0004_chat_message_pins"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("role_permissions")


def downgrade() -> None:
    op.create_table(
        "role_permissions",
        sa.Column("role_name", sa.String(length=40), nullable=False),
        sa.Column("permission", sa.String(length=80), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("public.uuid_generate_v7()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("role_name", "permission"),
    )
