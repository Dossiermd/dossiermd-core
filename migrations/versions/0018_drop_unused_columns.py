"""drop the columns, the index and the extension nothing uses

No code reads these columns. ``secops_blocks`` keeps ``created_by_admin_id``, which already tells a
console block from a CLI one. ``import_runs.errors_ciphertext`` held a copy of messages the preview
returns. The exercise search reads the whole catalogue, so its trigram index answered nothing.

``vector`` held the assistant's embeddings until they were encrypted. PostgreSQL drops an extension
from its own catalogue, so this also works on an image that no longer ships pgvector.

Revision ID: 0018_drop_unused_columns
Revises: 0016_one_stored_reading_value
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0018_drop_unused_columns"
down_revision = "0016_one_stored_reading_value"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("ai_jobs", "finished_at", "TIMESTAMP WITH TIME ZONE"),
    ("archive_imports", "last_imported_at", "TIMESTAMP WITH TIME ZONE"),
    ("break_glass_requests", "vetoed_at", "TIMESTAMP WITH TIME ZONE"),
    ("import_runs", "errors_ciphertext", "BYTEA"),
    ("inbound_addresses", "disabled_at", "TIMESTAMP WITH TIME ZONE"),
    ("mcp_tokens", "replaced_by", "UUID"),
    ("member_links", "proposed_by_user_id", "UUID REFERENCES users (id) ON DELETE SET NULL"),
    ("member_links", "shared_label_ciphertext", "BYTEA"),
    ("outward_blobs", "ciphertext_sha256", "BYTEA"),
    ("report_schedules", "display_fallback", "JSON"),
    ("secops_alerts", "notified_severity", "VARCHAR(8)"),
    ("secops_blocks", "created_via", "VARCHAR(8) NOT NULL DEFAULT 'cli'"),
    ("secops_blocks", "lifted_by_admin_id", "UUID"),
    ("webauthn_credentials", "transports", "VARCHAR(128)"),
)


def upgrade() -> None:
    # A CHECK constraint on one of these columns goes with it.
    for table, column, _ in _COLUMNS:
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {column}")
    op.execute("DROP INDEX IF EXISTS ix_exercise_catalog_name_trgm")
    op.execute("DROP EXTENSION IF EXISTS vector")


def downgrade() -> None:
    # The extension stays away: nothing used it, and the standard image cannot create it.
    for table, column, definition in _COLUMNS:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {definition}")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_exercise_catalog_name_trgm "
        "ON exercise_catalog_items USING gin (lower(name) gin_trgm_ops)"
    )
