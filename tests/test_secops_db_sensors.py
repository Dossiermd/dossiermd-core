"""Database sensor logic: catalog readings turned into deltas, and what the baseline keeps."""

import ast
import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.audit.log import AuditDetails
from app.config import get_settings
from app.services import audit_retention
from app.services.audit_retention import _WORKER_PRINCIPAL, _record_prune
from app.services.secops import db_sensors, state
from app.services.secops.constants import (
    DB_DEPLOY_GRACE_S,
    PRUNE_STALE_S,
    REDISCOVERY_LOOKBACK_S,
)
from app.services.secops.db_sensors import (
    DbReadings,
    apply_baseline,
    read_catalogs,
    record_unsupported,
)

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
MINUTE = timedelta(seconds=60)
BACKUP_ROLE_ID = 16400
OTHER_ROLE_ID = 16401
ROLLUP_FAMILY = "0f4b1f3e-6a2d-4c55-9f6e-2f7f2e8f1a11"
# A table name standing in for the decoy an extension registers (app/extensions.py).
REGISTERED_DECOY = "registered_decoy"


def _register_decoy(monkeypatch, table=REGISTERED_DECOY):
    monkeypatch.setattr(db_sensors, "decoys", lambda: SimpleNamespace(table=table))


def reading(**changed) -> DbReadings:
    values = {
        "unsupported": False,
        "activity_visible": True,
        "copy_visible": True,
        "stats_visible": True,
        "unknown_apps": (),
        "copy_out": 0,
        "role_hash": "roles-one",
        "decoy_scans": 0,
        "decoy_live": 5,
        "audit_deletes": 0,
        "audit_live": 100,
    }
    return DbReadings(**{**values, **changed})


class _Catalog:
    """A Postgres session for the SQLite lane, which has no pg_stat views."""

    def __init__(self, *, clients=(), copies=(), role_id=BACKUP_ROLE_ID, stats_reset=None):
        self.params = {}
        self.rows = {
            db_sensors._ACTIVITY_SQL: list(clients),
            db_sensors._COPY_SQL: list(copies),
            db_sensors._ROLES_SQL: [("dossiermd_app", False, False, False)],
            db_sensors._STATS_SQL: [
                (REGISTERED_DECOY, 3, 0, 5),
                ("audit_logs", 7, 11, 100),
            ],
            db_sensors._STATS_RESET_SQL: [(stats_reset,)],
            db_sensors._STATS_VISIBLE_SQL: [(True,)],
            db_sensors._BACKUP_ROLE_SQL: [(role_id,)],
        }

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    @asynccontextmanager
    async def _savepoint(self):
        yield

    def begin_nested(self):
        return self._savepoint()

    async def execute(self, statement, params=None):
        self.params[str(statement)] = params
        return SimpleNamespace(all=lambda: self.rows[str(statement)])


def _declare_backup(monkeypatch, window="02:00-03:00"):
    settings = get_settings()
    monkeypatch.setattr(settings, "secops_backup_role", "dossiermd_backup")
    monkeypatch.setattr(settings, "secops_backup_window", window)


async def _prune_row(session, operation, phase, *, count=0, at=NOW):
    await _record_prune(
        session,
        _WORKER_PRINCIPAL,
        operation,
        at,
        AuditDetails(phase=phase, count=count, cutoffs=(None, None, None)),
    )
    await session.flush()


async def test_sqlite_reports_unsupported(db_session):
    readings = await read_catalogs(db_session, NOW)

    assert readings.unsupported is True
    assert readings.activity_visible is False
    assert readings.copy_visible is False
    assert readings.stats_visible is None
    assert readings.unknown_apps == ()
    assert readings.copy_out == 0
    assert readings.role_hash is None
    assert readings.decoy_scans is None
    assert readings.decoy_live is None
    assert readings.audit_deletes is None
    assert readings.audit_live is None


async def test_record_unsupported_keeps_the_baseline(db_session):
    await apply_baseline(db_session, reading(decoy_scans=9), NOW)

    await record_unsupported(db_session, NOW + MINUTE)

    stored = await state.read_baseline(db_session)
    assert stored["unsupported"] is True
    assert stored["taken_at"] == (NOW + MINUTE).isoformat()
    assert stored["decoy_scans"] == 9


async def test_a_good_reading_clears_unsupported(db_session):
    await record_unsupported(db_session, NOW)

    await apply_baseline(db_session, reading(), NOW + MINUTE)

    assert (await state.read_baseline(db_session))["unsupported"] is False


async def test_first_reading_is_baseline_only(db_session):
    deltas = await apply_baseline(
        db_session, reading(decoy_scans=7, audit_deletes=40, role_hash="r"), NOW
    )

    assert deltas.canary_scans == 0
    assert deltas.role_changed is False
    assert deltas.stats_reset is False
    assert deltas.unexplained_deletes == 0
    stored = await state.read_baseline(db_session)
    assert stored["decoy_scans"] == 7
    assert stored["audit_deletes"] == 40
    assert stored["role_hash"] == "r"
    assert stored["audit_live"] == 100
    assert stored["unexplained_streak"] == 0


async def test_first_reading_still_reports_what_is_happening_now(db_session):
    deltas = await apply_baseline(db_session, reading(unknown_apps=("psql",), copy_out=2), NOW)

    assert deltas.unknown_apps == ("psql",)
    assert deltas.copy_out == 2


async def test_every_reading_stamps_time_and_views(db_session):
    await apply_baseline(db_session, reading(), NOW)
    later = NOW + MINUTE

    await apply_baseline(db_session, reading(copy_visible=False), later)

    stored = await state.read_baseline(db_session)
    assert stored["taken_at"] == later.isoformat()
    assert stored["views"] == {"activity": True, "copy": False}
    assert stored["unsupported"] is False


async def test_unreadable_value_is_stored_as_none_never_the_last_good_one(db_session):
    await apply_baseline(db_session, reading(role_hash="r", decoy_scans=3, audit_deletes=4), NOW)

    await apply_baseline(
        db_session, reading(role_hash=None, decoy_scans=None, audit_deletes=None), NOW + MINUTE
    )

    stored = await state.read_baseline(db_session)
    assert stored["role_hash"] is None
    assert stored["decoy_scans"] is None
    assert stored["audit_deletes"] is None


async def test_decoy_scan_delta(db_session):
    await apply_baseline(db_session, reading(decoy_scans=3), NOW)

    deltas = await apply_baseline(db_session, reading(decoy_scans=5), NOW + MINUTE)

    assert deltas.canary_scans == 2
    assert deltas.stats_reset is False


@pytest.mark.parametrize("field", ["decoy_scans", "audit_deletes"])
async def test_negative_delta_is_stats_reset_never_a_silent_rebaseline(db_session, field):
    await apply_baseline(db_session, reading(**{field: 10}), NOW)

    reset = await apply_baseline(db_session, reading(**{field: 4}), NOW + MINUTE)
    rising = await apply_baseline(db_session, reading(**{field: 4}), NOW + 2 * MINUTE)

    assert reset.stats_reset is True
    assert reset.canary_scans == 0
    assert reset.unexplained_deletes == 0
    assert rising.stats_reset is False


async def test_role_hash_change(db_session):
    await apply_baseline(db_session, reading(role_hash="one"), NOW)

    same = await apply_baseline(db_session, reading(role_hash="one"), NOW + MINUTE)
    changed = await apply_baseline(db_session, reading(role_hash="two"), NOW + 2 * MINUTE)

    assert same.role_changed is False
    assert changed.role_changed is True


async def test_unreadable_role_is_not_a_role_change(db_session):
    await apply_baseline(db_session, reading(role_hash="one"), NOW)

    deltas = await apply_baseline(db_session, reading(role_hash=None), NOW + MINUTE)

    assert deltas.role_changed is False


async def test_unexplained_needs_two_readings(db_session):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)

    held = await apply_baseline(db_session, reading(audit_deletes=3), NOW + MINUTE)
    stored = await state.read_baseline(db_session)
    fired = await apply_baseline(db_session, reading(audit_deletes=3), NOW + 2 * MINUTE)
    quiet = await apply_baseline(db_session, reading(audit_deletes=3), NOW + 3 * MINUTE)

    assert held.unexplained_deletes == 0
    assert stored["unexplained_streak"] == 3
    assert fired.unexplained_deletes == 3
    assert quiet.unexplained_deletes == 0


async def test_held_deletes_are_cleared_by_evidence_that_lands_late(db_session):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    await apply_baseline(db_session, reading(audit_deletes=3), NOW + MINUTE)

    await _prune_row(db_session, uuid.uuid4(), "batch", count=3, at=NOW + MINUTE)
    deltas = await apply_baseline(db_session, reading(audit_deletes=3), NOW + 2 * MINUTE)

    assert deltas.unexplained_deletes == 0
    assert (await state.read_baseline(db_session))["unexplained_streak"] == 0


async def test_prune_batches_explain_deletes(db_session):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    operation = uuid.uuid4()
    await _prune_row(db_session, operation, "request")
    await _prune_row(db_session, operation, "batch", count=6)
    await _prune_row(db_session, operation, "batch", count=4)
    await _prune_row(db_session, operation, "complete", count=10)

    first = await apply_baseline(db_session, reading(audit_deletes=10), NOW + MINUTE)
    second = await apply_baseline(db_session, reading(audit_deletes=10), NOW + 2 * MINUTE)

    assert first.unexplained_deletes == 0
    assert second.unexplained_deletes == 0
    stored = await state.read_baseline(db_session)
    assert stored["prune_credit"] == 0
    assert stored["unexplained_streak"] == 0


async def test_prune_counts_lagging_behind_the_evidence_wait_in_credit(db_session):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    await _prune_row(db_session, uuid.uuid4(), "batch", count=8)

    early = await apply_baseline(db_session, reading(audit_deletes=0), NOW + MINUTE)
    late = await apply_baseline(db_session, reading(audit_deletes=8), NOW + 2 * MINUTE)
    after = await apply_baseline(db_session, reading(audit_deletes=8), NOW + 3 * MINUTE)

    assert (early.unexplained_deletes, late.unexplained_deletes) == (0, 0)
    assert after.unexplained_deletes == 0


async def test_prune_spanning_two_ticks_is_explained(db_session):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    operation = uuid.uuid4()
    # `_record_prune` stamps every row with the prune's start, so the later batch predates
    # the reading it lands after.
    await _prune_row(db_session, operation, "request")
    await _prune_row(db_session, operation, "batch", count=5)
    first = await apply_baseline(db_session, reading(audit_deletes=5), NOW + MINUTE)

    await _prune_row(db_session, operation, "batch", count=5)
    await _prune_row(db_session, operation, "complete", count=10)
    second = await apply_baseline(db_session, reading(audit_deletes=10), NOW + 2 * MINUTE)
    third = await apply_baseline(db_session, reading(audit_deletes=16), NOW + 3 * MINUTE)
    fourth = await apply_baseline(db_session, reading(audit_deletes=16), NOW + 4 * MINUTE)

    assert (first.unexplained_deletes, second.unexplained_deletes) == (0, 0)
    # Each batch counted once: six more deletes have no credit left to hide behind.
    assert third.unexplained_deletes == 0
    assert fourth.unexplained_deletes == 6


@pytest.mark.parametrize("ending", ["failed", "abandoned"])
async def test_rolled_back_prune_batch_is_explained(db_session, ending):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    operation = uuid.uuid4()
    await _prune_row(db_session, operation, "request")
    if ending == "failed":
        await _prune_row(db_session, operation, "failed")
    at = NOW + timedelta(seconds=PRUNE_STALE_S + 1)
    size = audit_retention.PRUNE_BATCH_SIZE

    await apply_baseline(db_session, reading(audit_deletes=size), at)
    deltas = await apply_baseline(db_session, reading(audit_deletes=size), at + MINUTE)
    held = await apply_baseline(db_session, reading(audit_deletes=size + 1), at + 2 * MINUTE)
    extra = await apply_baseline(db_session, reading(audit_deletes=size + 1), at + 3 * MINUTE)

    assert deltas.unexplained_deletes == 0
    assert held.unexplained_deletes == 0
    # One batch's credit, once: the operation does not grant it again on every reading.
    assert extra.unexplained_deletes == 1


async def test_running_prune_grants_no_credit_before_it_goes_stale(db_session):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    await _prune_row(db_session, uuid.uuid4(), "request")

    await apply_baseline(
        db_session, reading(audit_deletes=2), NOW + timedelta(seconds=PRUNE_STALE_S - 1)
    )

    assert (await state.read_baseline(db_session))["prune_credit"] == 0


async def test_prune_credit_lapses(db_session):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    await _prune_row(db_session, uuid.uuid4(), "batch", count=50)
    await apply_baseline(db_session, reading(audit_deletes=0), NOW + MINUTE)
    assert (await state.read_baseline(db_session))["prune_credit"] == 50

    past = NOW + timedelta(seconds=REDISCOVERY_LOOKBACK_S + 1)
    await apply_baseline(db_session, reading(audit_deletes=0), past - MINUTE)
    await apply_baseline(db_session, reading(audit_deletes=0), past)
    stored = await state.read_baseline(db_session)
    assert stored["prune_credit"] == 0
    assert stored["credited_prune_rows"] == []
    assert stored["credited_prune_ops"] == []

    await apply_baseline(db_session, reading(audit_deletes=2), past + MINUTE)
    deltas = await apply_baseline(db_session, reading(audit_deletes=2), past + 2 * MINUTE)
    assert deltas.unexplained_deletes == 2


async def test_raw_delete_with_no_prune_evidence_is_unexplained(db_session):
    await apply_baseline(db_session, reading(audit_deletes=20), NOW)

    await apply_baseline(db_session, reading(audit_deletes=21), NOW + MINUTE)
    deltas = await apply_baseline(db_session, reading(audit_deletes=21), NOW + 2 * MINUTE)

    assert deltas.unexplained_deletes == 1


async def _pruned_at(session, at, count):
    operation = uuid.uuid4()
    await _prune_row(session, operation, "request", at=at)
    await _prune_row(session, operation, "batch", count=count, at=at)
    await _prune_row(session, operation, "complete", count=count, at=at)


async def test_gap_past_the_lookback_keeps_its_prune_evidence(db_session):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    await _pruned_at(db_session, NOW + timedelta(hours=1), 10000)
    back = NOW + timedelta(hours=5)

    first = await apply_baseline(db_session, reading(audit_deletes=10000), back)
    second = await apply_baseline(db_session, reading(audit_deletes=10000), back + MINUTE)

    assert (first.unexplained_deletes, second.unexplained_deletes) == (0, 0)


async def test_raw_delete_inside_a_long_gap_still_fires(db_session):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    await _pruned_at(db_session, NOW + timedelta(hours=1), 10000)
    back = NOW + timedelta(hours=5)

    await apply_baseline(db_session, reading(audit_deletes=10005), back)
    deltas = await apply_baseline(db_session, reading(audit_deletes=10005), back + MINUTE)

    assert deltas.unexplained_deletes == 5


async def test_prune_begun_just_before_a_long_gap_is_explained(db_session):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    # The batch lands after the reading and carries the prune's earlier start.
    await _pruned_at(db_session, NOW - MINUTE, 10000)
    back = NOW + timedelta(hours=5)

    await apply_baseline(db_session, reading(audit_deletes=10000), back)
    deltas = await apply_baseline(db_session, reading(audit_deletes=10000), back + MINUTE)

    assert deltas.unexplained_deletes == 0


@pytest.mark.parametrize("cut", ["unsupported", "unreadable"])
async def test_a_reading_without_the_counter_does_not_age_the_evidence(db_session, cut):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    await _pruned_at(db_session, NOW + timedelta(hours=1), 10000)
    if cut == "unsupported":
        await record_unsupported(db_session, NOW + timedelta(hours=4))
    else:
        await apply_baseline(db_session, reading(audit_deletes=None), NOW + timedelta(hours=4))
    back = NOW + timedelta(hours=5)

    await apply_baseline(db_session, reading(audit_deletes=10000), back)
    deltas = await apply_baseline(db_session, reading(audit_deletes=10000), back + MINUTE)

    assert deltas.unexplained_deletes == 0


async def test_widened_evidence_narrows_again(db_session):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    await _pruned_at(db_session, NOW + timedelta(hours=1), 50)
    back = NOW + timedelta(hours=5)
    await apply_baseline(db_session, reading(audit_deletes=0), back)
    assert (await state.read_baseline(db_session))["prune_credit"] == 50

    await apply_baseline(db_session, reading(audit_deletes=0), back + MINUTE)

    stored = await state.read_baseline(db_session)
    assert stored["prune_credit"] == 0
    assert stored["credited_prune_rows"] == []


async def test_killed_prune_holds_its_deletes_until_it_goes_stale(db_session):
    size = audit_retention.PRUNE_BATCH_SIZE
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    await _prune_row(db_session, uuid.uuid4(), "request", at=NOW + MINUTE)
    stale = NOW + MINUTE + timedelta(seconds=PRUNE_STALE_S + 1)

    seen = [
        await apply_baseline(db_session, reading(audit_deletes=size), at)
        for at in (NOW + 2 * MINUTE, NOW + 3 * MINUTE, stale - MINUTE)
    ]
    assert (await state.read_baseline(db_session))["unexplained_streak"] == size
    settled = await apply_baseline(db_session, reading(audit_deletes=size), stale)
    after = await apply_baseline(db_session, reading(audit_deletes=size), stale + MINUTE)

    assert [deltas.unexplained_deletes for deltas in seen] == [0, 0, 0]
    assert (settled.unexplained_deletes, after.unexplained_deletes) == (0, 0)
    assert (await state.read_baseline(db_session))["unexplained_streak"] == 0


async def test_killed_prune_covers_one_batch_and_no_more(db_session):
    size = audit_retention.PRUNE_BATCH_SIZE
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    await _prune_row(db_session, uuid.uuid4(), "request", at=NOW)
    stale = NOW + timedelta(seconds=PRUNE_STALE_S + 1)

    held = await apply_baseline(db_session, reading(audit_deletes=size + 7), NOW + MINUTE)
    fired = await apply_baseline(db_session, reading(audit_deletes=size + 7), stale)

    assert held.unexplained_deletes == 0
    assert fired.unexplained_deletes == 7


async def test_raw_delete_during_a_running_prune_fires_when_it_ends(db_session):
    await apply_baseline(db_session, reading(audit_deletes=0), NOW)
    operation = uuid.uuid4()
    await _prune_row(db_session, operation, "request")
    await _prune_row(db_session, operation, "batch", count=10)

    running = await apply_baseline(db_session, reading(audit_deletes=13), NOW + MINUTE)
    await _prune_row(db_session, operation, "complete", count=10)
    ended = await apply_baseline(db_session, reading(audit_deletes=13), NOW + 2 * MINUTE)

    assert running.unexplained_deletes == 0
    assert ended.unexplained_deletes == 3


@pytest.mark.parametrize("field", ["decoy_scans", "audit_deletes"])
async def test_a_counter_gap_keeps_the_delta(db_session, field):
    await apply_baseline(db_session, reading(**{field: 3}), NOW)
    await apply_baseline(db_session, reading(**{field: None}), NOW + MINUTE)

    resumed = await apply_baseline(db_session, reading(**{field: 500}), NOW + 2 * MINUTE)
    after = await apply_baseline(db_session, reading(**{field: 500}), NOW + 3 * MINUTE)

    assert (resumed.canary_scans, after.unexplained_deletes) == (
        (497, 0) if field == "decoy_scans" else (0, 497)
    )


async def test_a_role_gap_keeps_the_change(db_session):
    await apply_baseline(db_session, reading(role_hash="one"), NOW)
    await apply_baseline(db_session, reading(role_hash=None), NOW + MINUTE)

    deltas = await apply_baseline(db_session, reading(role_hash="two"), NOW + 2 * MINUTE)

    assert deltas.role_changed is True


@pytest.mark.parametrize("field", ["decoy_scans", "audit_deletes"])
async def test_a_counter_gap_still_shows_a_reset(db_session, field):
    await apply_baseline(db_session, reading(**{field: 500}), NOW)
    await apply_baseline(db_session, reading(**{field: None}), NOW + MINUTE)

    deltas = await apply_baseline(db_session, reading(**{field: 2}), NOW + 2 * MINUTE)

    assert deltas.stats_reset is True


async def test_a_gap_changes_only_what_it_hid(db_session):
    await apply_baseline(db_session, reading(decoy_scans=3, audit_deletes=7, role_hash="r"), NOW)
    await apply_baseline(
        db_session, reading(decoy_scans=None, audit_deletes=None, role_hash=None), NOW + MINUTE
    )

    resumed = await apply_baseline(
        db_session, reading(decoy_scans=3, audit_deletes=7, role_hash="r"), NOW + 2 * MINUTE
    )

    assert resumed.canary_scans == 0
    assert resumed.role_changed is False
    assert resumed.stats_reset is False
    assert (await state.read_baseline(db_session))["unexplained_streak"] == 0


@pytest.mark.parametrize("ending", ["batch", "failed", "abandoned"])
async def test_prune_older_than_the_first_reading_grants_no_credit(db_session, ending):
    operation = uuid.uuid4()
    at = NOW - timedelta(hours=1)
    await _prune_row(db_session, operation, "request", at=at)
    if ending == "batch":
        await _prune_row(db_session, operation, "batch", count=10000, at=at)
        await _prune_row(db_session, operation, "complete", count=10000, at=at)
    elif ending == "failed":
        await _prune_row(db_session, operation, "failed", at=at)

    await apply_baseline(db_session, reading(audit_deletes=10000), NOW)
    assert (await state.read_baseline(db_session))["prune_credit"] == 0
    await apply_baseline(db_session, reading(audit_deletes=19000), NOW + MINUTE)
    deltas = await apply_baseline(db_session, reading(audit_deletes=19000), NOW + 2 * MINUTE)

    assert deltas.unexplained_deletes == 9000


async def test_truncate_is_unexplained(db_session):
    # TRUNCATE leaves n_tup_del alone, so only the live count shows it.
    await apply_baseline(db_session, reading(audit_deletes=7, audit_live=1000), NOW)

    held = await apply_baseline(db_session, reading(audit_deletes=7, audit_live=3), NOW + MINUTE)
    fired = await apply_baseline(
        db_session, reading(audit_deletes=7, audit_live=3), NOW + 2 * MINUTE
    )
    quiet = await apply_baseline(
        db_session, reading(audit_deletes=7, audit_live=3), NOW + 3 * MINUTE
    )

    assert held.unexplained_deletes == 0
    assert fired.unexplained_deletes == 997
    assert quiet.unexplained_deletes == 0


@pytest.mark.parametrize(
    ("deletes", "live"),
    [(0, 900), (0, 501), (600_000, 390_000), (990, 4), (0, 1000)],
    ids=["estimate-dip", "under-half", "big-prune", "prune-with-estimate", "unchanged"],
)
async def test_live_fall_the_deletes_explain_is_not_a_truncate(db_session, deletes, live):
    start = 1_000_000 if deletes == 600_000 else 1000
    await apply_baseline(db_session, reading(audit_deletes=0, audit_live=start), NOW)
    await _pruned_at(db_session, NOW, deletes)

    first = await apply_baseline(
        db_session, reading(audit_deletes=deletes, audit_live=live), NOW + MINUTE
    )
    second = await apply_baseline(
        db_session, reading(audit_deletes=deletes, audit_live=live), NOW + 2 * MINUTE
    )

    assert (first.unexplained_deletes, second.unexplained_deletes) == (0, 0)


async def test_truncate_after_a_prune_is_not_hidden_by_it(db_session):
    await apply_baseline(db_session, reading(audit_deletes=0, audit_live=1000), NOW)
    await _pruned_at(db_session, NOW, 900)

    await apply_baseline(db_session, reading(audit_deletes=900, audit_live=0), NOW + MINUTE)
    deltas = await apply_baseline(
        db_session, reading(audit_deletes=900, audit_live=0), NOW + 2 * MINUTE
    )

    assert deltas.unexplained_deletes == 100


@pytest.mark.parametrize("deletes", [0, 40])
async def test_counters_wiped_by_a_crash_are_a_reset_not_a_truncate(db_session, deletes):
    # A crash or a failover empties pg_stat, with no delete counted to go negative at 0.
    await apply_baseline(
        db_session, reading(audit_deletes=deletes, audit_scans=50, audit_live=1000), NOW
    )

    reset = await apply_baseline(
        db_session, reading(audit_deletes=0, audit_scans=1, audit_live=0), NOW + MINUTE
    )
    after = await apply_baseline(
        db_session, reading(audit_deletes=0, audit_scans=2, audit_live=0), NOW + 2 * MINUTE
    )

    assert reset.stats_reset is True
    assert (reset.unexplained_deletes, after.unexplained_deletes) == (0, 0)
    assert after.stats_reset is False


EARLIER_RESET = "2026-11-06T09:00:00+00:00"
LATER_RESET = "2026-11-06T11:59:30+00:00"
NEVER_RESET = ""


@pytest.mark.parametrize("before", [EARLIER_RESET, NEVER_RESET])
async def test_a_moved_reset_time_is_a_reset_with_every_counter_at_rest(db_session, before):
    # A reset and an ANALYZE leave the scan count at 0 and the live count where it was.
    await apply_baseline(db_session, reading(stats_reset_at=before), NOW)

    moved = await apply_baseline(db_session, reading(stats_reset_at=LATER_RESET), NOW + MINUTE)
    after = await apply_baseline(db_session, reading(stats_reset_at=LATER_RESET), NOW + 2 * MINUTE)

    assert moved.stats_reset is True
    assert after.stats_reset is False


async def test_a_second_reset_is_seen_while_the_live_count_is_still_zero(db_session):
    await apply_baseline(db_session, reading(stats_reset_at=EARLIER_RESET), NOW)
    await apply_baseline(
        db_session, reading(stats_reset_at=LATER_RESET, decoy_live=0), NOW + MINUTE
    )

    second = await apply_baseline(
        db_session,
        reading(stats_reset_at="2026-11-06T12:01:30+00:00", decoy_live=0),
        NOW + 2 * MINUTE,
    )

    assert second.stats_reset is True


async def test_the_first_reset_time_ever_read_is_no_reset(db_session):
    # The baseline predates this field, or the database was reset long before the first reading.
    await apply_baseline(db_session, reading(), NOW)

    first = await apply_baseline(db_session, reading(stats_reset_at=LATER_RESET), NOW + MINUTE)

    assert first.stats_reset is False


@pytest.mark.parametrize(("resumed", "moved"), [(EARLIER_RESET, False), (LATER_RESET, True)])
async def test_a_reset_time_gap_changes_only_what_it_hid(db_session, resumed, moved):
    await apply_baseline(db_session, reading(stats_reset_at=EARLIER_RESET), NOW)
    await apply_baseline(db_session, reading(stats_reset_at=None), NOW + MINUTE)

    deltas = await apply_baseline(db_session, reading(stats_reset_at=resumed), NOW + 2 * MINUTE)

    assert deltas.stats_reset is moved


@pytest.mark.parametrize(
    ("column", "expected"),
    [(None, NEVER_RESET), (datetime(2026, 11, 6, 9, 0, tzinfo=UTC), EARLIER_RESET)],
)
async def test_a_database_never_reset_is_a_reading(column, expected):
    readings = await read_catalogs(_Catalog(stats_reset=column), NOW)

    assert readings.stats_reset_at == expected


async def test_decoy_reset_does_not_excuse_a_truncate(db_session):
    await apply_baseline(db_session, reading(decoy_scans=9, audit_scans=50, audit_live=1000), NOW)

    await apply_baseline(
        db_session, reading(decoy_scans=0, audit_scans=51, audit_live=0), NOW + MINUTE
    )
    deltas = await apply_baseline(
        db_session, reading(decoy_scans=0, audit_scans=52, audit_live=0), NOW + 2 * MINUTE
    )

    assert deltas.unexplained_deletes == 1000


async def test_catalog_read_maps_every_view(monkeypatch):
    _register_decoy(monkeypatch)
    session = _Catalog(clients=[("dm-api", OTHER_ROLE_ID), ("psql", OTHER_ROLE_ID)])

    readings = await read_catalogs(session, NOW)

    assert readings.unsupported is False
    assert readings.activity_visible is True
    assert readings.copy_visible is True
    assert readings.stats_visible is True
    assert readings.unknown_apps == ("psql",)
    assert readings.copy_out == 0
    assert len(readings.role_hash) == 64
    assert (readings.decoy_scans, readings.decoy_live) == (3, 5)
    assert (readings.audit_deletes, readings.audit_live) == (11, 100)
    assert readings.audit_scans == 7
    assert session.params[db_sensors._STATS_SQL] == {
        "decoy": REGISTERED_DECOY,
        "audit": "audit_logs",
    }


async def test_without_a_registered_decoy_only_the_audit_counters_are_read(monkeypatch):
    # The core names no decoy table: the extension that plants one registers it.
    monkeypatch.setattr(db_sensors, "decoys", lambda: None)
    session = _Catalog()

    readings = await read_catalogs(session, NOW)

    assert session.params[db_sensors._STATS_SQL] == {"decoy": "", "audit": "audit_logs"}
    assert (readings.decoy_scans, readings.decoy_live) == (None, None)
    assert (readings.audit_deletes, readings.audit_live) == (11, 100)


async def test_role_hash_ignores_row_order():
    one = _Catalog()
    two = _Catalog()
    rows = [("a", False, False, False), ("b", True, False, False)]
    one.rows[db_sensors._ROLES_SQL] = rows
    two.rows[db_sensors._ROLES_SQL] = rows[::-1]

    assert (await read_catalogs(one, NOW)).role_hash == (await read_catalogs(two, NOW)).role_hash


async def test_backup_role_inside_window_is_exempt(monkeypatch):
    _declare_backup(monkeypatch)
    session = _Catalog(copies=[(BACKUP_ROLE_ID,)])

    readings = await read_catalogs(session, NOW.replace(hour=2, minute=30))

    assert readings.copy_out == 0
    assert session.params[db_sensors._BACKUP_ROLE_SQL] == {"role": "dossiermd_backup"}


async def test_backup_exemption_is_by_role_id(monkeypatch):
    _declare_backup(monkeypatch)
    session = _Catalog(copies=[(BACKUP_ROLE_ID,), (OTHER_ROLE_ID,)])

    readings = await read_catalogs(session, NOW.replace(hour=2, minute=30))

    assert readings.copy_out == 1


@pytest.mark.parametrize(
    ("window", "hour", "minute", "copies"),
    [
        ("02:00-03:00", 1, 59, 1),
        ("02:00-03:00", 2, 0, 0),
        ("02:00-03:00", 3, 0, 1),
        ("23:00-01:00", 23, 30, 0),
        ("23:00-01:00", 0, 30, 0),
        ("23:00-01:00", 1, 0, 1),
    ],
)
async def test_outside_window_is_not(monkeypatch, window, hour, minute, copies):
    _declare_backup(monkeypatch, window)
    session = _Catalog(copies=[(BACKUP_ROLE_ID,)])

    readings = await read_catalogs(session, NOW.replace(hour=hour, minute=minute))

    assert readings.copy_out == copies


@pytest.mark.parametrize(
    ("role", "window"),
    [("", "02:00-03:00"), ("dossiermd_backup", "")],
    ids=["no-role", "no-window"],
)
async def test_half_a_declaration_exempts_nothing(monkeypatch, role, window):
    monkeypatch.setattr(get_settings(), "secops_backup_role", role)
    monkeypatch.setattr(get_settings(), "secops_backup_window", window)
    session = _Catalog(copies=[(BACKUP_ROLE_ID,)])

    readings = await read_catalogs(session, NOW.replace(hour=2, minute=30))

    assert readings.copy_out == 1


async def test_backup_role_inside_window_is_not_an_unknown_app(monkeypatch):
    _declare_backup(monkeypatch)
    session = _Catalog(clients=[("pg_dump", BACKUP_ROLE_ID), ("pg_dump", OTHER_ROLE_ID)])

    inside = await read_catalogs(session, NOW.replace(hour=2, minute=30))
    session.rows[db_sensors._ACTIVITY_SQL] = [("pg_dump", BACKUP_ROLE_ID)]
    only_declared = await read_catalogs(session, NOW.replace(hour=2, minute=30))
    outside = await read_catalogs(session, NOW.replace(hour=9))

    assert inside.unknown_apps == ("pg_dump",)
    assert only_declared.unknown_apps == ()
    assert outside.unknown_apps == ("pg_dump",)


async def test_declared_extra_app_is_expected(monkeypatch):
    session = _Catalog(clients=[("metabase", OTHER_ROLE_ID)])
    assert (await read_catalogs(session, NOW)).unknown_apps == ("metabase",)

    monkeypatch.setattr(get_settings(), "secops_db_expected_apps", ["metabase"])

    assert (await read_catalogs(session, NOW)).unknown_apps == ()


async def test_unknown_apps_are_distinct_and_sorted():
    session = _Catalog(
        clients=[("zeta", OTHER_ROLE_ID), ("alpha", OTHER_ROLE_ID), ("zeta", OTHER_ROLE_ID)]
    )

    assert (await read_catalogs(session, NOW)).unknown_apps == ("alpha", "zeta")


async def _take(session, at, monkeypatch, *, started, **changed):
    monkeypatch.setattr(db_sensors, "_PROCESS_STARTED", started)
    return await apply_baseline(session, reading(**changed), at)


async def test_deploy_grace_hides_unknown_apps_for_15_minutes(db_session, monkeypatch):
    old = NOW - timedelta(days=3)
    new = NOW + timedelta(seconds=30)
    apps = {"unknown_apps": ("old-container",), "copy_out": 1}
    grace = timedelta(seconds=DB_DEPLOY_GRACE_S)
    await _take(db_session, NOW, monkeypatch, started=old)

    first = await _take(db_session, NOW + MINUTE, monkeypatch, started=new, **apps)
    last = await _take(
        db_session, new + grace - timedelta(seconds=1), monkeypatch, started=new, **apps
    )
    over = await _take(db_session, new + grace, monkeypatch, started=new, **apps)

    assert first.unknown_apps == ()
    assert last.unknown_apps == ()
    assert over.unknown_apps == ("old-container",)
    # The grace is for names. A COPY is never an old container.
    assert (first.copy_out, last.copy_out) == (1, 1)


async def test_deploy_grace_opens_on_a_migration_job(db_session, monkeypatch):
    # PRE_DEPLOY runs while the old worker still ticks, before any new process exists.
    started = NOW - timedelta(days=3)
    grace = timedelta(seconds=DB_DEPLOY_GRACE_S)
    apps = {"unknown_apps": ("old-container",)}
    await _take(db_session, NOW, monkeypatch, started=started)

    job = await _take(
        db_session, NOW + MINUTE, monkeypatch, started=started, migrating=True, **apps
    )
    still = await _take(
        db_session, NOW + 20 * MINUTE, monkeypatch, started=started, migrating=True, **apps
    )
    after = await _take(
        db_session, NOW + 20 * MINUTE + grace - MINUTE, monkeypatch, started=started, **apps
    )
    over = await _take(db_session, NOW + 20 * MINUTE + grace, monkeypatch, started=started, **apps)

    assert job.unknown_apps == ()
    assert still.unknown_apps == ()
    assert after.unknown_apps == ()
    assert over.unknown_apps == ("old-container",)


async def test_no_deploy_evidence_means_no_grace(db_session, monkeypatch):
    started = NOW - MINUTE
    apps = {"unknown_apps": ("evil-tool",)}

    first = await _take(db_session, NOW, monkeypatch, started=started, **apps)
    second = await _take(db_session, NOW + MINUTE, monkeypatch, started=started, **apps)

    assert first.unknown_apps == ("evil-tool",)
    assert second.unknown_apps == ("evil-tool",)


async def test_an_older_replica_taking_the_tick_opens_no_grace(db_session, monkeypatch):
    young = NOW - timedelta(hours=1)
    old = NOW - timedelta(days=3)
    apps = {"unknown_apps": ("evil-tool",)}
    await _take(db_session, NOW, monkeypatch, started=young)

    first = await _take(db_session, NOW + MINUTE, monkeypatch, started=old, **apps)
    back = await _take(db_session, NOW + 2 * MINUTE, monkeypatch, started=young, **apps)

    assert first.unknown_apps == ("evil-tool",)
    assert back.unknown_apps == ("evil-tool",)


async def test_a_future_deploy_mark_opens_no_grace(db_session, monkeypatch):
    started = NOW - timedelta(days=3)
    await _take(db_session, NOW, monkeypatch, started=started)
    stored = await state.read_baseline(db_session)
    await state.write_baseline(
        db_session, {**stored, "deploy_seen_at": (NOW + timedelta(days=30)).isoformat()}
    )

    deltas = await _take(
        db_session, NOW + MINUTE, monkeypatch, started=started, unknown_apps=("evil-tool",)
    )

    assert deltas.unknown_apps == ("evil-tool",)


async def test_migration_job_is_seen_and_expected():
    readings = await read_catalogs(_Catalog(clients=[("dm-migrate", OTHER_ROLE_ID)]), NOW)
    quiet = await read_catalogs(_Catalog(clients=[("dm-worker", OTHER_ROLE_ID)]), NOW)

    assert readings.migrating is True
    assert readings.unknown_apps == ()
    assert quiet.migrating is False


async def test_rollup_prefix_allowed_and_suffix_never_stored(db_session):
    name = f"dm-rollup:{ROLLUP_FAMILY}"
    session = _Catalog(clients=[(name, OTHER_ROLE_ID), ("evil-tool", OTHER_ROLE_ID)])

    readings = await read_catalogs(session, NOW)
    await apply_baseline(db_session, readings, NOW)

    assert readings.unknown_apps == ("evil-tool",)
    stored = json.dumps(await state.read_baseline(db_session))
    assert ROLLUP_FAMILY not in stored
    assert "evil-tool" not in stored


def test_query_text_is_never_selected():
    source = Path(db_sensors.__file__).read_text()
    statements = [
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and "SELECT" in node.value
        and "FROM" in node.value
    ]

    assert len(statements) >= 4
    assert not any("query" in statement.lower() for statement in statements)
    assert not any("*" in statement for statement in statements)


def test_every_rule_reads_only_real_delta_fields():
    from dataclasses import fields

    from app.services.secops.db_sensors import DbDeltas
    from app.services.secops.rules import RULE_BY_ID

    known = {field.name for field in fields(DbDeltas)}
    for rule in RULE_BY_ID.values():
        assert set(rule.reads_db) <= known, rule.id
    assert RULE_BY_ID["insider.audit_tamper"].reads_db == ("unexplained_deletes",)


async def test_a_failed_rule_keeps_only_the_deltas_it_reads(db_session):
    pending = {
        "canary_scans": 3,
        "role_changed": True,
        "stats_reset": True,
        "unexplained_deletes": 4,
    }
    await state.write_baseline(db_session, {"pending": pending})
    await db_sensors.mark_delivered(db_session, ["insider.audit_tamper", "no.such_rule"])
    assert (await state.read_baseline(db_session))["pending"] == {"unexplained_deletes": 4}
    await db_sensors.mark_delivered(db_session, [])
    assert (await state.read_baseline(db_session))["pending"] == {}
