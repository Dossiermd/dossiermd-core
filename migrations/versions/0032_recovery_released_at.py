"""when a 72-hour recovery last gave a device a family's keys

Revision ID: 0032_recovery_released_at
Revises: 0028_drop_server_held_keys
Create Date: 2026-12-28
"""

from __future__ import annotations

from alembic import op

revision = "0032_recovery_released_at"
down_revision = "0028_drop_server_held_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE family_keys ADD COLUMN IF NOT EXISTS recovery_released_at "
        "TIMESTAMP WITH TIME ZONE"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE family_keys DROP COLUMN IF EXISTS recovery_released_at")
