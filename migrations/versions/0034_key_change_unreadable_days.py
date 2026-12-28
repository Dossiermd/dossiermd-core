"""how many damaged days a key change kept

Revision ID: 0034_key_change_unreadable_days
Revises: 0031_drop_plain_share_links
Create Date: 2026-12-28
"""

from __future__ import annotations

from alembic import op

revision = "0034_key_change_unreadable_days"
down_revision = "0031_drop_plain_share_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE family_key_changes ADD COLUMN IF NOT EXISTS unreadable_days "
        "INTEGER NOT NULL DEFAULT 0"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE family_key_changes DROP COLUMN IF EXISTS unreadable_days")
