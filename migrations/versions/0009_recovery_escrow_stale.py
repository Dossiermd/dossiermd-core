"""mark a 72-hour recovery copy out of date after an email change

The recovery service binds each family's escrow copy to its owner's sign-in address when it
was sealed, and refuses a hold started with any other address. An email change now marks the
owner's copies out of date until a signed-in device seals them again under the new address.

Revision ID: 0009_recovery_escrow_stale
Revises: 0008_intake_reminder_occurrence
Create Date: 2026-12-21
"""

from __future__ import annotations

from alembic import op

revision = "0009_recovery_escrow_stale"
down_revision = "0008_intake_reminder_occurrence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE family_keys "
        "ADD COLUMN IF NOT EXISTS recovery_escrow_stale BOOLEAN NOT NULL DEFAULT false"
    )
    op.execute(
        "ALTER TABLE family_keys ADD COLUMN IF NOT EXISTS recovery_escrow_owner_id UUID "
        "REFERENCES users(id) ON DELETE SET NULL"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE family_keys DROP COLUMN IF EXISTS recovery_escrow_owner_id")
    op.execute("ALTER TABLE family_keys DROP COLUMN IF EXISTS recovery_escrow_stale")
