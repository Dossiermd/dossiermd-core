"""one mcp grant per sign-in

Each approved AI-assistant sign-in has a grant of its own, so a token no longer needs to name the
sign-in it descends from inside a shared grant.

Revision ID: 0017_mcp_grant_per_sign_in
Revises: 0011_kept_links_and_codes
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0017_mcp_grant_per_sign_in"
down_revision = "0011_kept_links_and_codes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE mcp_tokens DROP COLUMN IF EXISTS chain_id")


def downgrade() -> None:
    op.execute("ALTER TABLE mcp_tokens ADD COLUMN IF NOT EXISTS chain_id UUID")
