"""Regression guard for the scaling indexes.

The SQLite test schema is built from the MODELS (conftest ``create_all``), and the
0001 baseline migration also builds from the models — so the composite indexes must
live on the model metadata, not only in the baseline migration. These tests pin the exact
index names + column orders the migration creates, so dropping one from a model (or
drifting the two apart) fails fast. No database required.
"""

from __future__ import annotations

from app.models import Base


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
    # The single-column indexes deliberately stay (see the model comment).
    assert indexes["ix_measurements_member_id"] == ("member_id",)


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
