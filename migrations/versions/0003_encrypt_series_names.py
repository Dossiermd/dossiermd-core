"""encrypt custom series names on ranges/notes and move the regimen class into the payload

On a family that holds its own keys, a custom series name ("HIV viral load") was stored in
clear on metric_ranges and measurement_annotations, and a medication's class ("ssri",
"insulin") in clear on supplements, even for items kept private. The series name now sits
beside its keyed blind index in ``custom_metric_ciphertext``; the class rides the encrypted
payload, so its column goes. Existing classes are not carried over: the hosted databases are
recreated, and a missing class reads as the one derived from the name.

Revision ID: 0003_encrypt_series_names
Revises: 0002_mcp_grant_redirect_host
Create Date: 2026-12-15
"""

from __future__ import annotations

from alembic import op

revision = "0003_encrypt_series_names"
down_revision = "0002_mcp_grant_redirect_host"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE metric_ranges ADD COLUMN IF NOT EXISTS custom_metric_ciphertext BYTEA")
    op.execute(
        "ALTER TABLE measurement_annotations "
        "ADD COLUMN IF NOT EXISTS custom_metric_ciphertext BYTEA"
    )
    op.execute("DROP INDEX IF EXISTS ix_supplements_class")
    op.execute("DROP INDEX IF EXISTS ix_supplements_supplement_class")
    op.execute("ALTER TABLE supplements DROP COLUMN IF EXISTS supplement_class")


def downgrade() -> None:
    op.execute("ALTER TABLE supplements ADD COLUMN IF NOT EXISTS supplement_class VARCHAR(30)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_supplements_supplement_class "
        "ON supplements (supplement_class)"
    )
    op.execute("ALTER TABLE measurement_annotations DROP COLUMN IF EXISTS custom_metric_ciphertext")
    op.execute("ALTER TABLE metric_ranges DROP COLUMN IF EXISTS custom_metric_ciphertext")
