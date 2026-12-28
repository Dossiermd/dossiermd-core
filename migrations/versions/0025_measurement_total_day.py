"""the day a phone's running total counts, so a fuller total replaces it

Totals saved before this have no day and keep matching on their exact time.

Revision ID: 0025_measurement_total_day
Revises: 0024_measurement_document
Create Date: 2026-12-27
"""

from __future__ import annotations

from alembic import op

revision = "0025_measurement_total_day"
down_revision = "0024_measurement_document"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE measurements ADD COLUMN IF NOT EXISTS total_day DATE")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_measurements_member_metric_total_day "
        "ON measurements (member_id, metric_type, total_day) WHERE total_day IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_measurements_member_metric_total_day")
    op.execute("ALTER TABLE measurements DROP COLUMN IF EXISTS total_day")
