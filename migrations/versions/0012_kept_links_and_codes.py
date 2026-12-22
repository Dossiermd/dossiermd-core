"""keep a replaced invitation link or email code until the new one is sent

``invitations.previous_*`` and ``email_challenges.previous_*`` hold the hashes of the link and
code a resend replaced, with their original expiry.

Revision ID: 0012_kept_links_and_codes
Revises: 0010_collection_files_left_out
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0012_kept_links_and_codes"
down_revision = "0010_collection_files_left_out"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE invitations ADD COLUMN IF NOT EXISTS previous_token VARCHAR(64)")
    op.execute(
        "ALTER TABLE invitations ADD COLUMN IF NOT EXISTS previous_expires_at "
        "TIMESTAMP WITH TIME ZONE"
    )
    op.execute(
        "ALTER TABLE email_challenges ADD COLUMN IF NOT EXISTS previous_code_hmac VARCHAR(64)"
    )
    op.execute(
        "ALTER TABLE email_challenges ADD COLUMN IF NOT EXISTS previous_link_hash VARCHAR(64)"
    )
    op.execute(
        "ALTER TABLE email_challenges ADD COLUMN IF NOT EXISTS previous_expires_at "
        "TIMESTAMP WITH TIME ZONE"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_invitations_previous_token "
        "ON invitations (previous_token)"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_email_challenges_previous_link_hash "
        "ON email_challenges (previous_link_hash)"
    )


def downgrade() -> None:
    op.drop_index("ix_email_challenges_previous_link_hash", table_name="email_challenges")
    op.drop_index("ix_invitations_previous_token", table_name="invitations")
    op.drop_column("email_challenges", "previous_expires_at")
    op.drop_column("email_challenges", "previous_link_hash")
    op.drop_column("email_challenges", "previous_code_hmac")
    op.drop_column("invitations", "previous_expires_at")
    op.drop_column("invitations", "previous_token")
