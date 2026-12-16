"""core baseline

The whole core schema in one revision. ``migrations/baseline/core_schema.sql`` is the core
schema, without the hosted extension's tables (those are the extension's own chain, with its
own version table), and ``core_data.sql`` holds the rows the schema is seeded with.

This is the first revision of the public repository; later schema changes are new revisions
on top of it. The numbered migrations from before v0.2.0 were squashed into this one, and their
files no longer exist.

Revision ID: 0001_core_baseline
Revises:
Create Date: 2026-12-12
"""

from __future__ import annotations

from pathlib import Path

from alembic import op
from sqlalchemy.util import await_only

revision = "0001_core_baseline"
down_revision = None
branch_labels = None
depends_on = None

_BASELINE = Path(__file__).resolve().parents[1] / "baseline"


def _run_script(name: str) -> None:
    # The dump holds functions with $$ bodies, so it runs as one simple-protocol script on
    # the driver connection rather than being split into statements.
    script = (_BASELINE / name).read_text(encoding="utf-8")
    await_only(op.get_bind().connection.driver_connection.execute(script))


def upgrade() -> None:
    _run_script("core_schema.sql")
    _run_script("core_data.sql")


def downgrade() -> None:
    raise NotImplementedError("The baseline is never downgraded: drop the database instead.")
