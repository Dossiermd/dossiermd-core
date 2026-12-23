"""one stored measurement value

A reading keeps only the value as entered; its canonical value is worked out on read, so the
stored copy, its metadata and the job that maintained it go away. The dropped candidate index was
also what served every read of ``measurements`` by family alone, so ``family_id`` gets its own.

Revision ID: 0016_one_stored_reading_value
Revises: 0015_mcp_grant_per_sign_in
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0016_one_stored_reading_value"
down_revision = "0015_mcp_grant_per_sign_in"
branch_labels = None
depends_on = None


def _repair_key(old: str, new: str) -> None:
    op.execute(f"DELETE FROM clinical_data_repair_state WHERE repair_key = '{old}'")
    op.execute(
        "ALTER TABLE clinical_data_repair_state DROP CONSTRAINT IF EXISTS ck_clinical_data_repair_key"
    )
    op.execute(
        "ALTER TABLE clinical_data_repair_state ADD CONSTRAINT ck_clinical_data_repair_key CHECK "
        f"(repair_key IN ('{new}','sleep_semantics_v1','condition_catalog_tree_nut_v1'))"
    )


def upgrade() -> None:
    # Dropping a column drops the index and check constraint that name it.
    op.execute(
        "ALTER TABLE measurements "
        "DROP COLUMN IF EXISTS canonical_value_ciphertext, "
        "DROP COLUMN IF EXISTS canonical_unit, "
        "DROP COLUMN IF EXISTS canonical_version, "
        "DROP COLUMN IF EXISTS canonical_status"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_measurements_family_id ON measurements (family_id)")
    op.execute("ALTER TABLE measurement_chunks DROP COLUMN IF EXISTS canonical_version")
    _repair_key("measurement_canonical_v1", "measurement_rollup_v1")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE measurements "
        "ADD COLUMN IF NOT EXISTS canonical_value_ciphertext BYTEA, "
        "ADD COLUMN IF NOT EXISTS canonical_unit VARCHAR(20), "
        "ADD COLUMN IF NOT EXISTS canonical_version INTEGER, "
        "ADD COLUMN IF NOT EXISTS canonical_status VARCHAR(20) NOT NULL DEFAULT 'pending' "
        "CONSTRAINT ck_measurements_canonical_status "
        "CHECK (canonical_status IN ('pending','ready','unconvertible','custom'))"
    )
    op.execute("ALTER TABLE measurement_chunks ADD COLUMN IF NOT EXISTS canonical_version INTEGER")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_measurements_canonical_candidates "
        "ON measurements (family_id, canonical_status, canonical_version, id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_measurement_chunks_canonical_candidates "
        "ON measurement_chunks (family_id, canonical_version, id)"
    )
    _repair_key("measurement_rollup_v1", "measurement_canonical_v1")
    op.execute("DROP INDEX IF EXISTS ix_measurements_family_id")
