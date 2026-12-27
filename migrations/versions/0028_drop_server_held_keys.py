"""drop what a family whose key the server could open stored

Every family's keys are on its members' devices. A family from before that has its key only in
``wrapped_dek``, so the migration stops, changing nothing, when it finds one.

Revision ID: 0028_drop_server_held_keys
Revises: 0025_measurement_total_day
Create Date: 2026-12-28
"""

from __future__ import annotations

from alembic import op

revision = "0028_drop_server_held_keys"
down_revision = "0025_measurement_total_day"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE
            old_families bigint;
        BEGIN
            IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'family_keys' AND column_name = 'custody_mode'
            ) THEN
                SELECT count(*) INTO old_families FROM family_keys WHERE custody_mode <> 'tno_v3';
                IF old_families > 0 THEN
                    RAISE EXCEPTION
                        '% families still have a key that only an older version can open', old_families
                        USING HINT = 'Export their data with the previous version and remove them, '
                            'then run this migration again.';
                END IF;
            END IF;
        END $$
        """
    )
    op.execute("ALTER TABLE family_keys DROP COLUMN IF EXISTS custody_mode")
    op.execute("ALTER TABLE family_keys DROP COLUMN IF EXISTS wrapped_dek")
    op.execute("ALTER TABLE break_glass_grants DROP COLUMN IF EXISTS wrapped_vault_bundle")


def downgrade() -> None:
    op.execute("ALTER TABLE break_glass_grants ADD COLUMN wrapped_vault_bundle bytea")
    op.execute("ALTER TABLE family_keys ADD COLUMN wrapped_dek bytea DEFAULT ''::bytea NOT NULL")
    op.execute(
        "ALTER TABLE family_keys "
        "ADD COLUMN custody_mode character varying(20) DEFAULT 'tno_v3' NOT NULL"
    )
    op.execute("ALTER TABLE family_keys ALTER COLUMN custody_mode SET DEFAULT 'legacy_kms'")
