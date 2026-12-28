"""a copy that stays when its original is deleted

Revision ID: 0029_measurement_left_at
Revises: 0028_drop_server_held_keys
Create Date: 2026-12-28
"""

from __future__ import annotations

from alembic import op

revision = "0029_measurement_left_at"
down_revision = "0028_drop_server_held_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE measurements ADD COLUMN IF NOT EXISTS left_at TIMESTAMP WITH TIME ZONE")
    op.execute("ALTER TABLE measurements ADD COLUMN IF NOT EXISTS left_from UUID")


def downgrade() -> None:
    op.execute("ALTER TABLE measurements DROP COLUMN IF EXISTS left_from")
    op.execute("ALTER TABLE measurements DROP COLUMN IF EXISTS left_at")
