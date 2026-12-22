"""mcp token refresh chains

Each AI-assistant sign-in starts its own refresh chain, and its access and refresh tokens carry
the chain's id, so a refresh ends only the access tokens of its own chain. Tokens issued before
this have no chain id; the first refresh of each starts one.

Revision ID: 0006_mcp_token_chains
Revises: 0005_report_schedule_failures
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0006_mcp_token_chains"
down_revision = "0005_report_schedule_failures"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE mcp_tokens ADD COLUMN IF NOT EXISTS chain_id UUID")


def downgrade() -> None:
    op.execute("ALTER TABLE mcp_tokens DROP COLUMN IF EXISTS chain_id")
