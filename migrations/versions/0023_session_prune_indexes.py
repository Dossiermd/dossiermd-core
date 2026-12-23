"""index the columns that point at sign-in sessions, for the hourly session prune

Deleting a row makes PostgreSQL look for the rows that point at it. Without an index on the
pointing column, each deleted session, refresh credential or browser context scans a whole table.
The partial index finds the few credentials that still hold a retry secret.

Revision ID: 0023_session_prune_indexes
Revises: 0022_operator_phones
Create Date: 2026-12-23
"""

from __future__ import annotations

from alembic import op

revision = "0023_session_prune_indexes"
down_revision = "0022_operator_phones"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("auth_sessions", "browser_context_id"),
    ("refresh_credentials", "successor_id"),
    ("auth_security_notices", "session_id"),
    ("admin_security_notices", "session_id"),
)


def upgrade() -> None:
    for table, column in _COLUMNS:
        op.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_{column} ON {table} ({column})")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_refresh_credentials_retry_envelope "
        "ON refresh_credentials (session_id) WHERE retry_envelope IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_refresh_credentials_retry_envelope")
    for table, column in _COLUMNS:
        op.execute(f"DROP INDEX IF EXISTS ix_{table}_{column}")
