"""the clock time of the reminder a dose answered

Revision ID: 0035_intake_reminder_time
Revises: 0032_recovery_released_at
Create Date: 2026-12-28
"""

from __future__ import annotations

from alembic import op

revision = "0035_intake_reminder_time"
down_revision = "0032_recovery_released_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE supplement_intakes ADD COLUMN IF NOT EXISTS reminder_time VARCHAR(5)")


def downgrade() -> None:
    op.execute("ALTER TABLE supplement_intakes DROP COLUMN IF EXISTS reminder_time")
