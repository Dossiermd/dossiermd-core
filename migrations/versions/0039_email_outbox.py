"""security emails that wait to be sent

Revision ID: 0039_email_outbox
Revises: 0035_intake_reminder_time
Create Date: 2026-12-29
"""

from __future__ import annotations

from alembic import op

revision = "0039_email_outbox"
down_revision = "0035_intake_reminder_time"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS email_outbox (
            id UUID NOT NULL PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            kind VARCHAR(40) NOT NULL,
            recipient VARCHAR(320) NOT NULL,
            dedupe_id VARCHAR(200) NOT NULL,
            params JSON NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            first_tried_at TIMESTAMP WITH TIME ZONE,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            next_attempt_at TIMESTAMP WITH TIME ZONE NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_email_outbox_user_id ON email_outbox (user_id)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_email_outbox_next_attempt_at"
        " ON email_outbox (next_attempt_at)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS email_outbox")
