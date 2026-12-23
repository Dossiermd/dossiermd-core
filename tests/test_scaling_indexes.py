"""Regression guard for the scaling indexes.

The SQLite test schema is built from the MODELS (conftest ``create_all``), and the
0001 baseline migration also builds from the models — so the composite indexes must
live on the model metadata, not only in the baseline migration. These tests pin the exact
index names + column orders the migration creates, so dropping one from a model (or
drifting the two apart) fails fast. No database required, except for the PostgreSQL lane's
check that the migrated schema and the query plans agree.
"""

from __future__ import annotations

import pytest
from sqlalchemy import event, text

from app import db
from app.models import Base
from app.services.idempotency import prune_idempotency_keys


def _index_columns(table_name: str) -> dict[str, tuple[str, ...]]:
    table = Base.metadata.tables[table_name]
    return {ix.name: tuple(c.name for c in ix.columns) for ix in table.indexes}


def test_audit_log_indexes_declared():
    indexes = _index_columns("audit_logs")
    assert indexes["ix_audit_logs_family_created"] == ("family_id", "created_at")
    assert indexes["ix_audit_logs_created_at"] == ("created_at",)


def test_measurement_series_index_declared():
    indexes = _index_columns("measurements")
    assert indexes["ix_measurements_member_metric_time"] == (
        "member_id",
        "metric_type",
        "measured_at",
    )
    # The first column of the composite serves person-only reads; family-only reads need their own.
    assert indexes["ix_measurements_family_id"] == ("family_id",)
    assert not {("member_id",), ("metric_type",)} & set(indexes.values())
    # Each of these has a query or a foreign key that needs it (listed in the migration that dropped the others).
    for column in ("measured_at", "custom_metric", "source_id", "origin_id", "written_by_user_id"):
        assert indexes[f"ix_measurements_{column}"] == (column,)


def test_idempotency_prune_indexes_declared():
    """One per statement of ``prune_idempotency_keys``."""
    assert _index_columns("idempotency_keys") == {
        "ix_idempotency_keys_created_at": ("created_at",),
        "ix_idempotency_keys_endpoint_created_at": ("endpoint", "created_at"),
        "ix_idempotency_keys_legacy_created_at": ("created_at",),
    }


@pytest.mark.parametrize(
    "parent", ["auth_sessions", "refresh_credentials", "browser_auth_contexts"]
)
def test_every_column_that_points_at_a_pruned_session_row_is_indexed(parent):
    """Each row ``sessions.prune`` deletes makes PostgreSQL look up the rows pointing at it."""
    for table in Base.metadata.tables.values():
        leading = {next(iter(ix.columns)).name for ix in table.indexes}
        leading.add(next(iter(table.primary_key.columns)).name)
        for key in table.foreign_keys:
            if key.column.table.name == parent:
                assert key.parent.name in leading, f"{table.name}.{key.parent.name}"


def test_the_session_prune_finds_retry_secrets_by_index():
    indexes = _index_columns("refresh_credentials")
    assert indexes["ix_refresh_credentials_retry_envelope"] == ("session_id",)


def test_single_active_row_indexes_declared():
    expected = {
        "break_glass_requests": {"uq_break_glass_requests_pending_grant": ("grant_id",)},
        "member_links": {
            "uq_member_links_active_a_member": ("connection_id", "a_member_id"),
            "uq_member_links_active_b_member": ("connection_id", "b_member_id"),
        },
    }
    for table, indexes in expected.items():
        unique = {ix.name for ix in Base.metadata.tables[table].indexes if ix.unique}
        assert unique == set(indexes)
        assert indexes.items() <= _index_columns(table).items()


def test_calendar_event_window_index_declared():
    indexes = _index_columns("calendar_events")
    assert indexes["ix_calendar_events_family_scheduled"] == ("family_id", "scheduled_for")


def test_notification_bell_index_declared():
    indexes = _index_columns("notifications")
    assert indexes["ix_notifications_family_due"] == ("family_id", "due_on")


def test_hot_path_indexes_declared():
    """The hottest filter/sort columns that were seq-scanning."""
    assert "ix_family_members_family_id" in _index_columns("family_members")
    assert "ix_memberships_family_id" in _index_columns("memberships")
    assert "ix_notifications_user_id" in _index_columns("notifications")
    assert _index_columns("medical_records")["ix_medical_records_member_type_occurred"] == (
        "member_id",
        "record_type",
        "occurred_on",
    )


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.asyncio
async def test_the_migrated_schema_has_the_models_indexes(pg_client):
    # The trigram index is created by the migrations only.
    only_migrated = {"ix_measurements_custom_metric_trgm"}
    async with db.SessionLocal() as session:
        for table in ("measurements", "idempotency_keys", "break_glass_requests", "member_links"):
            migrated = set(
                await session.scalars(
                    text(
                        "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
                        "AND tablename = :table AND indexname ~ '^(ix_|uq_)'"
                    ),
                    {"table": table},
                )
            )
            meta = Base.metadata.tables[table]
            declared = {ix.name for ix in meta.indexes}
            declared |= {c.name for c in meta.constraints if str(c.name).startswith("uq_")}
            assert migrated - only_migrated == declared, table


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.asyncio
async def test_every_idempotency_prune_statement_can_use_its_index(pg_client):
    """With sequential scans priced out, each delete the prune really sends must be able to
    use the index made for it. A predicate no index serves would still scan the table."""
    statements: list[tuple[str, tuple]] = []

    def capture(_conn, _cursor, statement, parameters, _context, _many):
        if statement.startswith("DELETE FROM idempotency_keys"):
            statements.append((statement, parameters))

    async with db.SessionLocal() as session:
        connection = await session.connection()
        sync_connection = connection.sync_connection
        event.listen(sync_connection, "before_cursor_execute", capture)
        await prune_idempotency_keys(session)
        event.remove(sync_connection, "before_cursor_execute", capture)

        await session.execute(text("SET LOCAL enable_seqscan = off"))
        connection = await session.connection()
        plans = []
        for sql, params in statements:
            plan = (await connection.exec_driver_sql(f"EXPLAIN {sql}", params)).scalars()
            plans.append("\n".join(plan))
            # On a nearly empty table this index is as cheap as the other two for the later
            # statements, so take it away (the transaction is rolled back).
            await session.execute(text("DROP INDEX IF EXISTS ix_idempotency_keys_created_at"))
        await session.rollback()
    assert len(plans) == 3
    for plan, index in zip(
        plans,
        (
            "ix_idempotency_keys_created_at",
            "ix_idempotency_keys_endpoint_created_at",
            "ix_idempotency_keys_legacy_created_at",
        ),
        strict=True,
    ):
        assert index in plan and "Seq Scan" not in plan, plan
