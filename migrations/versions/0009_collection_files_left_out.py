"""collection files left out

A scan study imported from an archive that had to leave out one of its private files keeps that
marker, so a doctor report doesn't print the study's name.

Revision ID: 0009_collection_files_left_out
Revises: 0008_intake_reminder_occurrence
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0009_collection_files_left_out"
down_revision = "0008_intake_reminder_occurrence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE document_collections "
        "ADD COLUMN IF NOT EXISTS files_left_out BOOLEAN NOT NULL DEFAULT false"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE document_collections DROP COLUMN IF EXISTS files_left_out")
