"""a copy that stays when its original is deleted

Revision ID: 0030_measurement_left_behind
Revises: 0026_graduation_link_keys
Create Date: 2026-12-28
"""

from __future__ import annotations

from alembic import op

revision = "0030_measurement_left_behind"
down_revision = "0026_graduation_link_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE measurements ADD COLUMN IF NOT EXISTS left_behind BOOLEAN "
        "DEFAULT false NOT NULL"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE measurements DROP COLUMN IF EXISTS left_behind")
