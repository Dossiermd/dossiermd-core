"""record which reminder occurrence a logged dose resolved

``supplement_intakes.reminder_event_id`` and ``reminder_on`` name the reminder and the date a
"taken" answered, so repeating that answer cannot log a second dose.

Revision ID: 0006_intake_reminder_occurrence
Revises: 0005_report_schedule_failures
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0006_intake_reminder_occurrence"
down_revision = "0005_report_schedule_failures"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE supplement_intakes ADD COLUMN IF NOT EXISTS reminder_event_id UUID")
    op.execute("ALTER TABLE supplement_intakes ADD COLUMN IF NOT EXISTS reminder_on DATE")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_supplement_intakes_reminder_occurrence "
        "ON supplement_intakes (family_id, reminder_event_id, reminder_on)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_supplement_intakes_reminder_occurrence")
    op.execute("ALTER TABLE supplement_intakes DROP COLUMN IF EXISTS reminder_on")
    op.execute("ALTER TABLE supplement_intakes DROP COLUMN IF EXISTS reminder_event_id")
