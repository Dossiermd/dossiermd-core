"""drop the columns only links the server could read used

Every share link and scheduled report is sealed on a device: the recipient proves its password
with ``auth_verifier``. ``password_hash`` and ``sealing`` have no reader left. A link from
before that was never activated: it stays unavailable, and the outward sweep deletes its row
like any other link that was never finished.

Revision ID: 0031_drop_plain_share_links
Revises: 0028_drop_server_held_keys
Create Date: 2026-12-28
"""

from __future__ import annotations

from alembic import op

revision = "0031_drop_plain_share_links"
down_revision = "0028_drop_server_held_keys"
branch_labels = None
depends_on = None

_TABLES = ("document_share_links", "profile_share_links", "report_schedules")


def upgrade() -> None:
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS password_hash")
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS sealing")


def downgrade() -> None:
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ADD COLUMN password_hash character varying(255)")
        op.execute(f"ALTER TABLE {table} ADD COLUMN sealing character varying(8)")
        # The previous release serves only rows it can tell are sealed.
        op.execute(f"UPDATE {table} SET sealing = 'v1'")
