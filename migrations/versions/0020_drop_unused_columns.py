"""drop the columns, the indexes, the rows and the extension nothing uses

No code reads these columns. ``secops_blocks`` keeps ``created_by_admin_id``, which already tells a
console block from a CLI one. ``import_runs.errors_ciphertext`` held a copy of messages the preview
returns. The exercise search reads the whole catalogue, so its trigram index answered nothing.

``vector`` held the assistant's embeddings until they were encrypted. PostgreSQL drops an extension
from its own catalogue, so this also works on an image that no longer ships pgvector.

The one-time repair jobs are gone, so their markers, their checkpoints and the index that found old
audit rows go too. ``clinical_data_repair_state`` keeps only what the rollup pause reads.

Revision ID: 0020_drop_unused_columns
Revises: 0019_family_key_changes
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0020_drop_unused_columns"
down_revision = "0019_family_key_changes"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("ai_jobs", "finished_at", "TIMESTAMP WITH TIME ZONE"),
    ("archive_imports", "last_imported_at", "TIMESTAMP WITH TIME ZONE"),
    ("break_glass_requests", "vetoed_at", "TIMESTAMP WITH TIME ZONE"),
    ("clinical_data_repair_state", "cursor", "UUID"),
    *(
        ("clinical_data_repair_state", name, "INTEGER NOT NULL DEFAULT 0")
        for name in (
            "registry_version",
            "processed_count",
            "ready_count",
            "unconvertible_count",
            "custom_count",
            "changed_count",
            "ambiguous_count",
            "private_skipped_count",
        )
    ),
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
_REPAIR_KEY = "ck_clinical_data_repair_key"
_REPAIR_MARKERS = (
    "'authority_repair_actors_v1','authority_repair_bridges_v1','authority_repair_assistant_v1',"
    "'condition_catalog_tree_nut_v1','audit_text_repair_v1','private_reminder_titles_v1'"
)


def _repair_keys(keys: str) -> None:
    table = "ALTER TABLE clinical_data_repair_state"
    op.execute(f"{table} DROP CONSTRAINT IF EXISTS {_REPAIR_KEY}")
    op.execute(f"{table} ADD CONSTRAINT {_REPAIR_KEY} CHECK (repair_key IN ({keys}))")


def upgrade() -> None:
    # A CHECK constraint on one of these columns goes with it.
    for table, column, _ in _COLUMNS:
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {column}")
    op.execute("DROP INDEX IF EXISTS ix_exercise_catalog_name_trgm")
    op.execute("DROP INDEX IF EXISTS ix_audit_logs_pending_id")
    op.execute(f"DELETE FROM instance_settings WHERE key IN ({_REPAIR_MARKERS})")
    op.execute("DELETE FROM clinical_data_repair_state WHERE repair_key <> 'measurement_rollup_v1'")
    _repair_keys("'measurement_rollup_v1'")
    # Only its owner may drop an extension. One that an administrator installed stays, unused.
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector' "
        "AND pg_has_role(extowner, 'USAGE')) THEN DROP EXTENSION vector; END IF; END $$"
    )


def downgrade() -> None:
    # The extension stays away: nothing used it, and the standard image cannot create it.
    for table, column, definition in _COLUMNS:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {definition}")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_exercise_catalog_name_trgm "
        "ON exercise_catalog_items USING gin (lower(name) gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_audit_logs_pending_id "
        "ON audit_logs (id) WHERE format_version != 1"
    )
    _repair_keys("'measurement_rollup_v1','sleep_semantics_v1','condition_catalog_tree_nut_v1'")
    op.execute(
        "ALTER TABLE clinical_data_repair_state "
        "ADD CONSTRAINT ck_clinical_data_repair_counts CHECK (processed_count >= 0 "
        "AND ready_count >= 0 AND unconvertible_count >= 0 AND custom_count >= 0), "
        "ADD CONSTRAINT ck_clinical_data_repair_catalog_counts CHECK (changed_count >= 0 "
        "AND ambiguous_count >= 0 AND private_skipped_count >= 0)"
    )
