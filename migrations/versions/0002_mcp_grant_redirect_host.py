"""mcp grant redirect host

Each AI-assistant grant records the host of the redirect URI it was consented for. A client may
register several redirect hosts, so the client row's first one does not say where a grant's
tokens went. Existing grants take their client's host.

Revision ID: 0002_mcp_grant_redirect_host
Revises: 0001_core_baseline
Create Date: 2026-12-14
"""

from __future__ import annotations

from alembic import op

revision = "0002_mcp_grant_redirect_host"
down_revision = "0001_core_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE mcp_grants ADD COLUMN IF NOT EXISTS redirect_host VARCHAR(255)")
    op.execute(
        "UPDATE mcp_grants SET redirect_host = mcp_clients.redirect_host "
        "FROM mcp_clients WHERE mcp_clients.id = mcp_grants.client_id "
        "AND mcp_grants.redirect_host IS NULL"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE mcp_grants DROP COLUMN IF EXISTS redirect_host")
