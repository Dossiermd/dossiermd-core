"""let an owner change a family's keys

``family_key_changes`` holds each family's latest key change and how it ended.
``family_keys.rotation_recommended_at`` is set when somebody who held the keys leaves.

Revision ID: 0020_family_key_changes
Revises: 0016_one_stored_reading_value
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0020_family_key_changes"
down_revision = "0016_one_stored_reading_value"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE family_keys ADD COLUMN IF NOT EXISTS rotation_recommended_at "
        "TIMESTAMP WITH TIME ZONE"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS family_key_changes ("
        "family_id UUID NOT NULL PRIMARY KEY REFERENCES families(id) ON DELETE CASCADE, "
        "attempt_id UUID NOT NULL, "
        "requested_by UUID REFERENCES users(id) ON DELETE SET NULL, "
        "requested_token_version INTEGER NOT NULL, "
        "status VARCHAR(16) NOT NULL, "
        "status_at TIMESTAMP WITH TIME ZONE NOT NULL, "
        "target_epoch INTEGER NOT NULL, "
        "payload JSON, "
        "stale_refs JSON, "
        "error VARCHAR(40), "
        "created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), "
        "updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now())"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_family_key_changes_status ON family_key_changes (status)"
    )


def downgrade() -> None:
    op.drop_table("family_key_changes")
    op.drop_column("family_keys", "rotation_recommended_at")
