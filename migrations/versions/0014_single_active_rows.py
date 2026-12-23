"""one pending emergency request per grant, one active link per person, index clean-up

``break_glass_requests``: at most one pending request per grant. ``member_links``: at most one
active link per person per connection, on each side.

``measurements``: drops three single-column indexes. ``member_id`` is the first column of
``ix_measurements_member_metric_time`` and ``family_id`` of
``ix_measurements_canonical_candidates``, delete cascades included, and no query filters on
``metric_type`` without one of them. What stays, and what needs it:

- ``measured_at``: a family's newest readings, recent series and time spans, with no person.
- ``custom_metric``: the search for unnamed (``h1:v3blind``) series, which usually finds none.
- ``source_id``, ``origin_id``, ``written_by_user_id``: foreign keys, for the delete of the row
  they point at.

``idempotency_keys``: one index per statement of ``prune_idempotency_keys``. ``user_id`` loses its
own index; it is the first column of ``uq_idempotency_user_key``.

Revision ID: 0014_single_active_rows
Revises: 0013_password_change_recovery
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0014_single_active_rows"
down_revision = "0013_password_change_recovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_break_glass_requests_pending_grant "
        "ON break_glass_requests (grant_id) WHERE status = 'pending'"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_member_links_active_a_member "
        "ON member_links (connection_id, a_member_id) WHERE status IN ('pending', 'confirmed')"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_member_links_active_b_member "
        "ON member_links (connection_id, b_member_id) WHERE status IN ('pending', 'confirmed')"
    )
    op.execute("DROP INDEX IF EXISTS ix_measurements_family_id")
    op.execute("DROP INDEX IF EXISTS ix_measurements_member_id")
    op.execute("DROP INDEX IF EXISTS ix_measurements_metric_type")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_idempotency_keys_created_at ON idempotency_keys (created_at)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_idempotency_keys_endpoint_created_at "
        "ON idempotency_keys (endpoint varchar_pattern_ops, created_at)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_idempotency_keys_legacy_created_at "
        "ON idempotency_keys (created_at) WHERE endpoint NOT LIKE '%:%'"
    )
    op.execute("DROP INDEX IF EXISTS ix_idempotency_keys_user_id")


def downgrade() -> None:
    op.execute("CREATE INDEX ix_idempotency_keys_user_id ON idempotency_keys (user_id)")
    op.execute("DROP INDEX ix_idempotency_keys_legacy_created_at")
    op.execute("DROP INDEX ix_idempotency_keys_endpoint_created_at")
    op.execute("DROP INDEX ix_idempotency_keys_created_at")
    op.execute("CREATE INDEX ix_measurements_metric_type ON measurements (metric_type)")
    op.execute("CREATE INDEX ix_measurements_member_id ON measurements (member_id)")
    op.execute("CREATE INDEX ix_measurements_family_id ON measurements (family_id)")
    op.execute("DROP INDEX uq_member_links_active_b_member")
    op.execute("DROP INDEX uq_member_links_active_a_member")
    op.execute("DROP INDEX uq_break_glass_requests_pending_grant")
