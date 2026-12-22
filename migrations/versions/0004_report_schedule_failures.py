"""report schedule delivery failures

A scheduled report whose email the relay refuses is retried a fixed number of times, then
moves to its next date. The schedule counts the refusals of its current run.

Revision ID: 0004_report_schedule_failures
Revises: 0003_encrypt_series_names
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0004_report_schedule_failures"
down_revision = "0003_encrypt_series_names"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE report_schedules "
        "ADD COLUMN IF NOT EXISTS delivery_failures INTEGER NOT NULL DEFAULT 0"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE report_schedules DROP COLUMN IF EXISTS delivery_failures")
