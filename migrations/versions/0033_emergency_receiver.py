"""who received an emergency link, and the family an activity entry's person acted for

Revision ID: 0033_emergency_receiver
Revises: 0031_drop_plain_share_links
Create Date: 2026-12-28
"""

from __future__ import annotations

from alembic import op

revision = "0033_emergency_receiver"
down_revision = "0031_drop_plain_share_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE break_glass_requests ADD COLUMN IF NOT EXISTS received_by_user_id UUID "
        "REFERENCES users(id) ON DELETE SET NULL"
    )
    op.execute("ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS actor_family_id UUID")


def downgrade() -> None:
    op.execute("ALTER TABLE audit_logs DROP COLUMN IF EXISTS actor_family_id")
    op.execute("ALTER TABLE break_glass_requests DROP COLUMN IF EXISTS received_by_user_id")
