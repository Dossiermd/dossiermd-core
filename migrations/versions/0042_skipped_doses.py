"""a logged dose can be a skipped one

Revision ID: 0042_skipped_doses
Revises: 0041_key_change_unreadable_days
Create Date: 2026-12-31
"""

from __future__ import annotations

from alembic import op

revision = "0042_skipped_doses"
down_revision = "0041_key_change_unreadable_days"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE supplement_intakes "
        "ADD COLUMN IF NOT EXISTS status VARCHAR(10) NOT NULL DEFAULT 'taken', "
        "DROP CONSTRAINT IF EXISTS ck_supplement_intakes_status, "
        "ADD CONSTRAINT ck_supplement_intakes_status CHECK (status IN ('taken', 'skipped'))"
    )


def downgrade() -> None:
    # Without the column a skipped dose would read as taken.
    op.execute("DELETE FROM supplement_intakes WHERE status = 'skipped'")
    op.execute("ALTER TABLE supplement_intakes DROP COLUMN status")
