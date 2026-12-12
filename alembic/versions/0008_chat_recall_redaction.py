"""Redact historical recall copies and retire invitations predating removal.

Revision ID: 0008_chat_recall_redaction
Revises: 0007_blog_postgres
"""

from alembic import op

revision = "0008_chat_recall_redaction"
down_revision = "0007_blog_postgres"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Include nested legacy edits. UNION deduplicates ids even for malformed
    # cyclic references; room matching prevents cross-room propagation.
    op.execute("""
        WITH RECURSIVE redacted(id, room_id) AS (
            SELECT id, room_id FROM chat_messages WHERE deleted_at IS NOT NULL
            UNION
            SELECT child.id, child.room_id
            FROM chat_messages child
            JOIN redacted parent
              ON child.room_id = parent.room_id
             AND child.payload -> 'x_meta' ->> 'message_id' = parent.id
            WHERE child.payload ->> 'x_type' IN (
                'messages.update', 'messages.delete', 'messages.sync.file',
                'messages.sync.finalize', 'messages.sync.links', 'edit', 'delete'
            )
        )
        UPDATE chat_messages message
           SET payload = '{}'::json, legacy_head = NULL,
               deleted_at = COALESCE(message.deleted_at, CURRENT_TIMESTAMP)
          FROM redacted
         WHERE message.id = redacted.id
    """)
    for table in ("chat_message_index", "chat_message_pins"):
        op.execute(f"""
            DELETE FROM {table} entry USING chat_messages message
            WHERE entry.message_id = message.id AND message.deleted_at IS NOT NULL
        """)
    # Preserve invitations created after removal: those are fresh invitations.
    op.execute("""
        UPDATE chat_invites invitation
           SET status = 'revoked', responded_at = member.left_at
          FROM chat_members member
         WHERE invitation.room_id = member.room_id
           AND invitation.invitee_id = member.user_id
           AND member.left_at IS NOT NULL
           AND invitation.created_at <= member.left_at
           AND invitation.status IN ('pending', 'accepted')
    """)


def downgrade() -> None:
    # A downgrade must never resurrect recalled bodies or revoked invitations.
    pass
