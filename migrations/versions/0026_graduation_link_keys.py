"""a handover link opens entries stored after it was made

Links made before this have no key of their own; they keep waiting for a keyed read.

Revision ID: 0026_graduation_link_keys
Revises: 0025_measurement_total_day
Create Date: 2026-12-27
"""

from __future__ import annotations

from alembic import op

revision = "0026_graduation_link_keys"
down_revision = "0025_measurement_total_day"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE invitations ADD COLUMN IF NOT EXISTS graduation_key BYTEA")
    op.execute("ALTER TABLE vault_batches ADD COLUMN IF NOT EXISTS graduation_wrap BYTEA")


def downgrade() -> None:
    op.execute("ALTER TABLE vault_batches DROP COLUMN IF EXISTS graduation_wrap")
    op.execute("ALTER TABLE invitations DROP COLUMN IF EXISTS graduation_key")
