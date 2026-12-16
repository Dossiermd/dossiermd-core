"""What the Postgres catalogs show, and what changed since the last reading.

Query text is never selected. Each read has its own savepoint, because a refused statement
would otherwise abort the tick's transaction and every read after it.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import read_prune_batch_count, read_prune_phase
from app.config import get_settings
from app.extensions import decoys
from app.models.audit import AuditAction, AuditLog
from app.services import audit_retention
from app.services.secops import state
from app.services.secops.constants import (
    DB_APP_PREFIXES,
    DB_DEPLOY_GRACE_S,
    EXPECTED_DB_APPS,
    PRUNE_STALE_S,
    REDISCOVERY_LOOKBACK_S,
)
from app.services.secops.deadman import PROCESS_STARTED as _PROCESS_STARTED

_AUDIT_TABLE = "audit_logs"
_MIGRATE_APP = "dm-migrate"
_PRUNE_ACTIONS = (AuditAction.audit_prune_request, AuditAction.audit_prune_result)
_PRUNE_TERMINAL = frozenset({"complete", "failed"})
_LIVE_ESTIMATE_ERROR = 20

# Without stats privilege another role's row shows a NULL backend_type and still shows its name,
# and auxiliary processes read NULL too, with an empty name.
_ACTIVITY_SQL = """
SELECT COALESCE(application_name, ''), usesysid
FROM pg_stat_activity
WHERE datname = current_database()
  AND (backend_type = 'client backend' OR (backend_type IS NULL AND application_name <> ''))
"""
_COPY_SQL = """
SELECT activity.usesysid
FROM pg_stat_progress_copy AS copy
LEFT JOIN pg_stat_activity AS activity ON activity.pid = copy.pid
WHERE copy.datname = current_database() AND copy.command = 'COPY TO'
"""
_ROLES_SQL = "SELECT rolname, rolsuper, rolcreaterole, rolbypassrls FROM pg_roles"
_STATS_SQL = """
SELECT relname, seq_scan + COALESCE(idx_scan, 0), n_tup_del, n_live_tup
FROM pg_stat_user_tables
WHERE schemaname = current_schema() AND relname IN (:decoy, :audit)
"""
_STATS_RESET_SQL = "SELECT stats_reset FROM pg_stat_database WHERE datname = current_database()"
_NEVER_RESET = ""
_STATS_VISIBLE_SQL = "SELECT pg_has_role(current_user, 'pg_read_all_stats', 'USAGE')"
_BACKUP_ROLE_SQL = "SELECT oid FROM pg_roles WHERE rolname = :role"


@dataclass(frozen=True)
class DbReadings:
    unsupported: bool
    activity_visible: bool
    copy_visible: bool
    stats_visible: bool | None
    unknown_apps: tuple[str, ...]
    copy_out: int
    role_hash: str | None
    decoy_scans: int | None
    decoy_live: int | None
    audit_deletes: int | None
    audit_live: int | None
    migrating: bool = False
    audit_scans: int | None = None
    stats_reset_at: str | None = None


@dataclass(frozen=True)
class DbDeltas:
    canary_scans: int
    role_changed: bool
    stats_reset: bool
    unexplained_deletes: int
    unknown_apps: tuple[str, ...]
    copy_out: int


@dataclass(frozen=True)
class _PruneLedger:
    credit: int
    rows: frozenset[str]
    ops: frozenset[str]
    prune_running: bool = False


_UNSUPPORTED = DbReadings(
    unsupported=True,
    activity_visible=False,
    copy_visible=False,
    stats_visible=None,
    unknown_apps=(),
    copy_out=0,
    role_hash=None,
    decoy_scans=None,
    decoy_live=None,
    audit_deletes=None,
    audit_live=None,
)


async def _attempt(session: AsyncSession, statement: str, **params: str) -> Sequence[Any] | None:
    try:
        async with session.begin_nested():
            return (await session.execute(text(statement), params)).all()
    except DBAPIError:
        return None


def _backup_window_open(now: datetime.datetime) -> bool:
    window = get_settings().secops_backup_window
    if not window:
        return False
    start, end = window.split("-")
    clock = now.astimezone(datetime.UTC).strftime("%H:%M")
    return start <= clock < end if start <= end else clock >= start or clock < end


async def _exempt_role(session: AsyncSession, now: datetime.datetime) -> int | None:
    role = get_settings().secops_backup_role
    if not role or not _backup_window_open(now):
        return None
    rows = await _attempt(session, _BACKUP_ROLE_SQL, role=role)
    return rows[0][0] if rows else None


def _unknown_apps(clients: Sequence[Any], exempt: int | None) -> tuple[str, ...]:
    allowed = EXPECTED_DB_APPS | set(get_settings().secops_db_expected_apps)
    return tuple(
        sorted(
            {
                name
                for name, role_id in clients
                if name not in allowed
                and not name.startswith(DB_APP_PREFIXES)
                and role_id != exempt
            }
        )
    )


def _role_hash(roles: Sequence[Any]) -> str:
    return hashlib.sha256(json.dumps(sorted(tuple(row) for row in roles)).encode()).hexdigest()


def _reset_time(rows: Sequence[Any] | None) -> str | None:
    """NULL means never reset, which is a reading: the first reset moves it off that."""
    if not rows:
        return None
    return rows[0][0].isoformat() if rows[0][0] is not None else _NEVER_RESET


async def read_catalogs(session: AsyncSession, now: datetime.datetime) -> DbReadings:
    if session.get_bind().dialect.name != "postgresql":
        return _UNSUPPORTED

    clients = await _attempt(session, _ACTIVITY_SQL)
    copies = await _attempt(session, _COPY_SQL)
    roles = await _attempt(session, _ROLES_SQL)
    # The decoy table is the one an extension registers (app/extensions.py); the core has none,
    # and an empty name matches no table, so its readings stay None.
    registered = decoys()
    decoy_table = registered.table if registered is not None else ""
    stats = await _attempt(session, _STATS_SQL, decoy=decoy_table, audit=_AUDIT_TABLE)
    if clients is None and copies is None and roles is None and stats is None:
        return _UNSUPPORTED

    reset_times = await _attempt(session, _STATS_RESET_SQL)
    visible = await _attempt(session, _STATS_VISIBLE_SQL)
    exempt = await _exempt_role(session, now)
    counters = {name: (scans, deletes, live) for name, scans, deletes, live in stats or ()}
    decoy = counters.get(decoy_table, (None, None, None)) if decoy_table else (None, None, None)
    audit = counters.get(_AUDIT_TABLE, (None, None, None))
    return DbReadings(
        unsupported=False,
        activity_visible=clients is not None,
        copy_visible=copies is not None,
        stats_visible=visible[0][0] if visible else None,
        unknown_apps=_unknown_apps(clients or (), exempt),
        copy_out=sum(1 for (role_id,) in copies or () if role_id != exempt),
        role_hash=_role_hash(roles) if roles is not None else None,
        decoy_scans=decoy[0],
        decoy_live=decoy[2],
        audit_deletes=audit[1],
        audit_live=audit[2],
        audit_scans=audit[0],
        migrating=any(name == _MIGRATE_APP for name, _ in clients or ()),
        stats_reset_at=_reset_time(reset_times),
    )


async def record_unsupported(session: AsyncSession, now: datetime.datetime) -> None:
    stored = await state.read_baseline(session)
    await state.write_baseline(
        session, {**stored, "unsupported": True, "taken_at": now.isoformat()}
    )


def _delta(previous: int | None, current: int | None) -> int:
    return current - previous if previous is not None and current is not None else 0


def _last_good(
    stored: dict[str, Any], readings: DbReadings, now: datetime.datetime
) -> dict[str, Any]:
    """What deltas run from, so an unreadable reading delays evidence instead of erasing it."""
    fresh = {
        "last_decoy_scans": readings.decoy_scans,
        "last_decoy_live": readings.decoy_live,
        "last_stats_reset_at": readings.stats_reset_at,
        "last_audit_deletes": readings.audit_deletes,
        "last_audit_scans": readings.audit_scans,
        "last_audit_live": readings.audit_live,
        "last_audit_read_at": now.isoformat() if readings.audit_deletes is not None else None,
        "last_role_hash": readings.role_hash,
    }
    return {key: stored.get(key) if value is None else value for key, value in fresh.items()}


def _vanished(previous_live: int | None, live: int | None, deletes: int) -> int:
    """Audit rows gone with no delete counted: TRUNCATE zeroes `n_live_tup`, not `n_tup_del`.

    `n_live_tup` is an estimate, so a small fall, or one small against the table, proves nothing.
    """
    if previous_live is None or live is None:
        return 0
    expected = previous_live - deletes
    fall = expected - live
    collapsed = fall * 2 > expected and fall * _LIVE_ESTIMATE_ERROR > previous_live
    return fall if collapsed else 0


def _as_utc(value: datetime.datetime) -> datetime.datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=datetime.UTC)


async def _prune_ledger(
    session: AsyncSession, stored: dict[str, Any], now: datetime.datetime
) -> _PruneLedger:
    """Deletes that prune evidence accounts for.

    `_record_prune` stamps every row with the prune's start, so a batch landing later predates
    the last reading: rows are tracked by id, never compared with `taken_at`. The delta runs
    from the last counter read, so after an outage the rows must reach back to it as well, and
    to a prune already running then.
    """
    floor = now - datetime.timedelta(seconds=REDISCOVERY_LOOKBACK_S)
    read_at = _stored_time(stored.get("last_audit_read_at"))
    if read_at is not None:
        floor = min(floor, read_at - datetime.timedelta(seconds=PRUNE_STALE_S))
    rows = (
        await session.execute(
            select(AuditLog.id, AuditLog.resource, AuditLog.reason, AuditLog.created_at).where(
                AuditLog.action.in_(_PRUNE_ACTIONS),
                AuditLog.created_at >= floor,
            )
        )
    ).all()
    if not rows:
        return _PruneLedger(0, frozenset(), frozenset())

    earned = 0
    credited_rows = set(stored.get("credited_prune_rows", ()))
    credited_ops = set(stored.get("credited_prune_ops", ()))
    stale_before = now - datetime.timedelta(seconds=PRUNE_STALE_S)
    phases: dict[str, set[str]] = {}
    stale_requests: set[str] = set()
    batch_rows: set[str] = set()
    for row_id, operation, reason, created_at in rows:
        phase = read_prune_phase(reason)
        if phase is None or operation is None:
            continue
        phases.setdefault(operation, set()).add(phase)
        if phase == "request" and _as_utc(created_at) < stale_before:
            stale_requests.add(operation)
        count = read_prune_batch_count(reason)
        if count is not None:
            batch_rows.add(str(row_id))
            if str(row_id) not in credited_rows:
                earned += count
                credited_rows.add(str(row_id))

    # A rolled-back DELETE still raises n_tup_del and leaves no batch row, and a dead worker
    # leaves no terminal row either.
    running = False
    for operation, seen in phases.items():
        ended = bool(seen & _PRUNE_TERMINAL)
        abandoned = operation in stale_requests and not ended
        running = running or ("request" in seen and not ended and not abandoned)
        if operation not in credited_ops and ("failed" in seen or abandoned):
            earned += audit_retention.PRUNE_BATCH_SIZE
            credited_ops.add(operation)

    # Before the first counter read these deletes are already inside the baseline.
    counted = stored.get("last_audit_deletes") is None
    return _PruneLedger(
        stored.get("prune_credit", 0) + (0 if counted else earned),
        frozenset(credited_rows & batch_rows),
        frozenset(credited_ops & phases.keys()),
        prune_running=running,
    )


def _settle_deletes(
    held: int, fresh: int, credit: int, *, prune_running: bool
) -> tuple[int, int, int]:
    """(unexplained, still held, credit left). `pg_stat` lags, so a delete waits one reading.

    A rolled-back batch raises `n_tup_del` at once, and the credit for it comes only when its
    prune ends or goes stale, so nothing is settled while one might still explain it.
    """
    unexplained = max(0, held - credit)
    credit = max(0, credit - held)
    still_held = max(0, fresh - credit)
    credit = max(0, credit - fresh)
    if prune_running:
        return 0, unexplained + still_held, credit
    return unexplained, still_held, credit


def _stored_time(value: str | None) -> datetime.datetime | None:
    return datetime.datetime.fromisoformat(value) if value else None


def _deploy_seen_at(
    stored: dict[str, Any], readings: DbReadings, now: datetime.datetime
) -> datetime.datetime | None:
    """The latest sign of a deploy.

    PRE_DEPLOY jobs run while the old worker still ticks, before any new process exists, so a
    visible migration job counts as well as a tick process newer than every earlier reader.
    """
    seen = _stored_time(stored.get("deploy_seen_at"))
    reader = _stored_time(stored.get("reader_started_at"))
    marks = [seen] if seen is not None else []
    if readings.migrating:
        marks.append(now)
    if reader is not None and _PROCESS_STARTED > reader:
        marks.append(_PROCESS_STARTED)
    return max(marks, default=None)


def _within_grace(deploy: datetime.datetime | None, now: datetime.datetime) -> bool:
    return deploy is not None and 0 <= (now - deploy).total_seconds() < DB_DEPLOY_GRACE_S


async def mark_delivered(session: AsyncSession, failed_rules: Sequence[str]) -> None:
    """Clears what the rules read. A crash before this fires again, onto the same alert.

    A delta is one-shot and the baseline moves before the rules run, so it waits in the baseline
    while a rule that reads it (`Rule.reads_db`) failed. The tick lock keeps the row to one writer.
    """
    from app.services.secops.rules import RULE_BY_ID

    stored = await state.read_baseline(session)
    pending = stored.get("pending", {})
    unread = {
        field
        for rule_id in failed_rules
        if rule_id in RULE_BY_ID
        for field in RULE_BY_ID[rule_id].reads_db
    }
    kept = {key: value for key, value in pending.items() if key in unread}
    await state.write_baseline(session, {**stored, "pending": kept})


async def with_owed(session: AsyncSession, deltas: DbDeltas) -> DbDeltas:
    """This reading's deltas plus what no rule has read yet."""
    owed = (await state.read_baseline(session)).get("pending", {})
    return replace(deltas, **owed)


async def apply_baseline(
    session: AsyncSession, readings: DbReadings, now: datetime.datetime
) -> DbDeltas:
    stored = await state.read_baseline(session)
    scans = _delta(stored.get("last_decoy_scans"), readings.decoy_scans)
    deletes = _delta(stored.get("last_audit_deletes"), readings.audit_deletes)
    # TRUNCATE leaves the audit scan count alone. A crash or a failover empties it with the rest.
    audit_reset = deletes < 0 or _delta(stored.get("last_audit_scans"), readings.audit_scans) < 0
    vanished = (
        0 if audit_reset else _vanished(stored.get("last_audit_live"), readings.audit_live, deletes)
    )
    ledger = await _prune_ledger(session, stored, now)
    unexplained, held, credit = _settle_deletes(
        stored.get("unexplained_streak", 0),
        max(0, deletes) + vanished,
        ledger.credit,
        prune_running=ledger.prune_running,
    )
    previous_roles = stored.get("last_role_hash")
    roles_moved = bool(
        previous_roles and readings.role_hash and previous_roles != readings.role_hash
    )
    # `seq_scan` rests at 0, so a reset right after a scan never reads negative. A reset also
    # zeroes `n_live_tup`, which rests at the seeded rows and needs no read of the decoy.
    decoy_reset = bool(stored.get("last_decoy_live")) and readings.decoy_live == 0
    # ANALYZE puts `n_live_tup` straight back. Even a single-table reset moves this stamp.
    previous_reset = stored.get("last_stats_reset_at")
    reset_moved = (
        previous_reset is not None
        and readings.stats_reset_at is not None
        and previous_reset != readings.stats_reset_at
    )
    stats_reset = scans < 0 or audit_reset or decoy_reset or reset_moved
    pending = stored.get("pending", {})
    deploy = _deploy_seen_at(stored, readings, now)
    reader = _stored_time(stored.get("reader_started_at")) or _PROCESS_STARTED

    await state.write_baseline(
        session,
        {
            "taken_at": now.isoformat(),
            "unsupported": False,
            "views": {"activity": readings.activity_visible, "copy": readings.copy_visible},
            "decoy_scans": readings.decoy_scans,
            "audit_deletes": readings.audit_deletes,
            "audit_live": readings.audit_live,
            "prune_credit": credit,
            "credited_prune_rows": sorted(ledger.rows),
            "credited_prune_ops": sorted(ledger.ops),
            "role_hash": readings.role_hash,
            "unexplained_streak": held,
            "deploy_seen_at": deploy.isoformat() if deploy is not None else None,
            "reader_started_at": max(reader, _PROCESS_STARTED).isoformat(),
            "decoy_key": stored.get("decoy_key"),
            "pending": {
                "canary_scans": pending.get("canary_scans", 0) + max(0, scans),
                "role_changed": pending.get("role_changed", False) or roles_moved,
                "stats_reset": pending.get("stats_reset", False) or stats_reset,
                "unexplained_deletes": pending.get("unexplained_deletes", 0) + unexplained,
            },
            **_last_good(stored, readings, now),
        },
    )
    return DbDeltas(
        canary_scans=max(0, scans),
        role_changed=roles_moved,
        stats_reset=stats_reset,
        unexplained_deletes=unexplained,
        unknown_apps=() if _within_grace(deploy, now) else readings.unknown_apps,
        copy_out=readings.copy_out,
    )
