"""link a reading to the document it was read from

Readings saved before this keep no link: nothing recorded which document they came from.

Revision ID: 0024_measurement_document
Revises: 0023_session_prune_indexes
Create Date: 2026-12-23
"""

from __future__ import annotations

from alembic import op

revision = "0024_measurement_document"
down_revision = "0023_session_prune_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE measurements ADD COLUMN IF NOT EXISTS document_id UUID "
        "REFERENCES documents (id) ON DELETE SET NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_measurements_document_id ON measurements (document_id)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE measurements DROP COLUMN IF EXISTS document_id")
