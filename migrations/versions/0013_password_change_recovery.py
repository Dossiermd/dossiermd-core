"""recover a password change whose answer was lost

The session that made a password change keeps the hash of that change's ID, a link to the
session the change issued and that session's first refresh credential, sealed under the ID.
The same device can then fetch it once more instead of being signed out.

Revision ID: 0013_password_change_recovery
Revises: 0010_collection_files_left_out
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0013_password_change_recovery"
down_revision = "0010_collection_files_left_out"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE auth_sessions ADD COLUMN IF NOT EXISTS change_id_hash VARCHAR(64)")
    op.execute(
        "ALTER TABLE auth_sessions ADD COLUMN IF NOT EXISTS replacement_session_id UUID "
        "REFERENCES auth_sessions(id) ON DELETE SET NULL"
    )
    op.execute("ALTER TABLE auth_sessions ADD COLUMN IF NOT EXISTS change_envelope BYTEA")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_auth_sessions_replacement_session_id "
        "ON auth_sessions (replacement_session_id)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE auth_sessions DROP COLUMN IF EXISTS change_envelope")
    op.execute("ALTER TABLE auth_sessions DROP COLUMN IF EXISTS replacement_session_id")
    op.execute("ALTER TABLE auth_sessions DROP COLUMN IF EXISTS change_id_hash")
