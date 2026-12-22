"""mark an ``other`` calendar event as a custom reminder

A person can write their own repeating reminder. It is an ``other`` event that belongs with the
reminders, not with the appointments.

Revision ID: 0014_custom_reminders
Revises: 0010_collection_files_left_out
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0014_custom_reminders"
down_revision = "0010_collection_files_left_out"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE calendar_events "
        "ADD COLUMN IF NOT EXISTS is_reminder BOOLEAN NOT NULL DEFAULT false"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE calendar_events DROP COLUMN IF EXISTS is_reminder")
