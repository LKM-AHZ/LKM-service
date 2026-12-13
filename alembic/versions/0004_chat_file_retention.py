"""Chat attachments: room access, seven-day expiry and library opt-in."""

import sqlalchemy as sa
from alembic import op

revision = "0004_chat_file_retention"
down_revision = "0003_chat_room_announcement_mute_number"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("library_files", sa.Column("chat_room_id", sa.String(64)))
    op.add_column("library_files", sa.Column("expires_at", sa.DateTime(timezone=True)))
    op.add_column("library_files", sa.Column("library_file_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_chat_file_library",
        "library_files",
        "library_files",
        ["library_file_id"],
        ["id"],
    )
    op.create_index("ix_library_files_expires_at", "library_files", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_library_files_expires_at", table_name="library_files")
    op.drop_constraint("fk_chat_file_library", "library_files", type_="foreignkey")
    op.drop_column("library_files", "library_file_id")
    op.drop_column("library_files", "expires_at")
    op.drop_column("library_files", "chat_room_id")
