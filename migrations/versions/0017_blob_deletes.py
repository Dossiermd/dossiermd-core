"""a queue of stored files to delete

One row per file whose row is gone, written in the transaction that removes the row, so a file
store that is down or a restart can no longer leave the file behind.

Revision ID: 0017_blob_deletes
Revises: 0016_one_stored_reading_value
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0017_blob_deletes"
down_revision = "0016_one_stored_reading_value"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS blob_deletes ("
        "id UUID PRIMARY KEY, "
        "backend VARCHAR(20) NOT NULL, "
        "ref VARCHAR(255) NOT NULL, "
        "attempts INTEGER NOT NULL DEFAULT 0, "
        "next_attempt_at TIMESTAMPTZ NOT NULL, "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_blob_deletes_next_attempt_at "
        "ON blob_deletes (next_attempt_at)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS blob_deletes")
