"""remember deleted connector nights/workouts and the kinds a sync could not fully read

``connector_deletions`` holds the identity of a synced night or workout the person deleted,
so the next sync or a reconnect's backfill does not write it again.
``integrations.coverage_withheld`` names the kinds and periods a pull skipped a row of, so the
phone's copy of them is accepted. ``sleep_entries.synced_night_of`` keeps the vendor's date of a
synced night the person moved.

Revision ID: 0004_connector_deletions
Revises: 0003_encrypt_series_names
Create Date: 2026-12-21
"""

from __future__ import annotations

from alembic import op

revision = "0004_connector_deletions"
down_revision = "0003_encrypt_series_names"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE integrations ADD COLUMN IF NOT EXISTS coverage_withheld TEXT")
    op.execute("ALTER TABLE sleep_entries ADD COLUMN IF NOT EXISTS synced_night_of DATE")
    op.execute(
        "CREATE TABLE IF NOT EXISTS connector_deletions ("
        "family_id UUID NOT NULL REFERENCES families (id) ON DELETE CASCADE, "
        "member_id UUID NOT NULL REFERENCES family_members (id) ON DELETE CASCADE, "
        "provider VARCHAR(40) NOT NULL, "
        "item_key VARCHAR(120) NOT NULL, "
        "id UUID PRIMARY KEY, "
        "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, "
        "updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, "
        "CONSTRAINT uq_connector_deletion_item UNIQUE (member_id, provider, item_key))"
    )
    for column in ("family_id", "member_id"):
        op.execute(
            f"CREATE INDEX IF NOT EXISTS ix_connector_deletions_{column} "
            f"ON connector_deletions ({column})"
        )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS connector_deletions")
    op.execute("ALTER TABLE sleep_entries DROP COLUMN IF EXISTS synced_night_of")
    op.execute("ALTER TABLE integrations DROP COLUMN IF EXISTS coverage_withheld")
