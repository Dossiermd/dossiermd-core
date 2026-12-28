"""keep each linked person's name, sealed for the other family

Links made before this have no such name: a pending one is dismissed and sent again.

Revision ID: 0027_link_names
Revises: 0025_measurement_total_day
Create Date: 2026-12-27
"""

from __future__ import annotations

from alembic import op

revision = "0027_link_names"
down_revision = "0025_measurement_total_day"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE member_links ADD COLUMN IF NOT EXISTS a_name_ciphertext BYTEA")
    op.execute("ALTER TABLE member_links ADD COLUMN IF NOT EXISTS b_name_ciphertext BYTEA")


def downgrade() -> None:
    op.execute("ALTER TABLE member_links DROP COLUMN IF EXISTS b_name_ciphertext")
    op.execute("ALTER TABLE member_links DROP COLUMN IF EXISTS a_name_ciphertext")
