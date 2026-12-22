"""the day a medication's current schedule began

Adherence scored days before a schedule edit against the new schedule. The item now stores the
first day its current schedule set the doses, and no earlier day is scored. The schedule before
that edit is kept so that undoing it on the same day gives the scored days back.

Revision ID: 0011_supplement_schedule_from
Revises: 0010_collection_files_left_out
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0011_supplement_schedule_from"
down_revision = "0010_collection_files_left_out"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE supplements ADD COLUMN IF NOT EXISTS schedule_from DATE")
    op.execute("ALTER TABLE supplements ADD COLUMN IF NOT EXISTS previous_schedule JSON")


def downgrade() -> None:
    op.execute("ALTER TABLE supplements DROP COLUMN IF EXISTS previous_schedule")
    op.execute("ALTER TABLE supplements DROP COLUMN IF EXISTS schedule_from")
