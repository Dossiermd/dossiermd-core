"""The restore/replay fence.

A v1/v2 restore commits a fresh ``pending`` :class:`RestoreReplay` generation in the SAME
transaction as the restored rows (:func:`mark_restore_pending`). Until the existing erasure
engine has replayed the current ledger and :func:`verify_replay_complete` has passed, every
ordinary database transaction refuses: :class:`app.db.RestoreGuardedSession`'s
``after_begin`` hook calls :func:`check_serving_gate` on the transaction's own working
connection before any application statement.

**PostgreSQL only** supplies the concurrent serving/recovery fence. Ordinary transactions
take :data:`RESTORE_REPLAY_LOCK_KEY` SHARED (``pg_try_advisory_xact_lock_shared``) on their
existing working connection and re-take it in every new transaction; the coordinator holds
it EXCLUSIVE on ONE separate, size-one control connection across all of its commits
(:func:`recovery_scope`). Ordinary traffic never opens a control connection.

SQLite is a test/dev backend: restore and replay refuse
with :class:`SQLiteRecoveryRefusedError` unless the test-only in-process gate is set by a
test fixture. No file lock, no process admission on SQLite.

Recovery sessions are bound to the live lease of the asyncio task that owns
:func:`recovery_scope`, at session construction. A spawned task, a stale lease or an HTTP
session (``app.db.ordinary_session``) never inherits that exception.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import Connection, or_, select, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

import app.db as _db
from app.models.erasure import ErasureRequest
from app.models.family import Family
from app.models.restore_replay import INCOMPLETE_SQL, RestoreReplay
from app.security.locks import RESTORE_REPLAY_LOCK_KEY

logger = logging.getLogger("dossiermd.erasure.restore")

RESTORE_REPLAY_MESSAGE = "Your records are being restored. Please try again shortly."
RESTORE_GATE_BUSY_MESSAGE = "The service is busy. Please try again shortly."
RESTORE_GATE_ADMISSION_SECONDS = 1.0
# The coordinator WAITS for the exclusive lock (bounded): PostgreSQL queues new shared
# try-locks behind a waiting exclusive request, so ordinary traffic answers busy while
# recovery waits for in-flight transactions instead of starving it.
RESTORE_EXCLUSIVE_WAIT_MS = 5000
RESTORE_EXCLUSIVE_ATTEMPTS = 3
_LOCK_TIMEOUT_SQLSTATE = "55P03"
_LEASE_KEY = "restore_recovery_lease"
_LOCK_PARAMS = {"namespace": RESTORE_REPLAY_LOCK_KEY[0], "resource": RESTORE_REPLAY_LOCK_KEY[1]}
_SHARED_SQL = text("SELECT pg_try_advisory_xact_lock_shared(:namespace, :resource)")
_EXCLUSIVE_SQL = text("SELECT pg_advisory_xact_lock(:namespace, :resource)")


class RestoreReplayPendingError(RuntimeError):
    """The gate was acquired, but a restored generation has not been replayed yet."""

    code = "restore_replay_pending"
    retry_after_seconds = 5

    def __init__(self) -> None:
        super().__init__("restore replay is incomplete")


class RestoreGateBusyError(RuntimeError):
    """Bounded admission, connection or try-lock refusal. Never means "allowed"."""

    code = "restore_gate_busy"
    retry_after_seconds = 1

    def __init__(self) -> None:
        super().__init__("restore gate is busy")


class SQLiteRecoveryRefusedError(RuntimeError):
    code = "sqlite_recovery_requires_offline_single_flight"
    message = "SQLite recovery requires offline single-flight mode."

    def __init__(self) -> None:
        super().__init__(self.message)


class RecoveryScopeRequiredError(RuntimeError):
    """A restore entered without the current task's live exclusive recovery scope."""

    def __init__(self) -> None:
        super().__init__("restore requires the exclusive recovery scope")


class ReplayIncompleteError(RuntimeError):
    """Verification refused completion; ``code`` is the marker's fixed ``last_error``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# Test-only in-process gate: set ONLY by a test fixture. Production
# code never writes it, so a SQLite deployment always refuses restore/replay.
_sqlite_offline_test_gate = False


@dataclasses.dataclass(eq=False)
class RecoveryLease:
    owner: asyncio.Task[Any] | None
    control: AsyncConnection | None = None
    live: bool = True

    async def ensure_control(self) -> None:
        """Abort when the exclusive control connection was lost: never continue a dead lease."""
        if not self.live:
            raise RestoreGateBusyError()
        if self.control is None:
            return
        try:
            await self.control.execute(text("SELECT 1"))
        except (SQLAlchemyError, OSError):
            self.live = False
            raise RestoreGateBusyError() from None


_active_lease: RecoveryLease | None = None


def _current_task() -> asyncio.Task[Any] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def current_lease() -> RecoveryLease | None:
    """The live lease owned by THIS task, else None (a copied context confers nothing)."""
    lease = _active_lease
    task = _current_task()
    if lease is not None and lease.live and task is not None and lease.owner is task:
        return lease
    return None


def bind_recovery_lease(session: Session) -> None:
    """Called by ``RestoreGuardedSession.__init__`` in the constructing coroutine."""
    lease = current_lease()
    if lease is not None:
        session.info[_LEASE_KEY] = lease


def drop_recovery_lease(session: Session) -> None:
    session.info.pop(_LEASE_KEY, None)


def _session_lease(session: Session) -> RecoveryLease | None:
    lease = session.info.get(_LEASE_KEY)
    return lease if isinstance(lease, RecoveryLease) and lease.live else None


def _incomplete() -> ColumnElement[bool]:
    # Only state complete + checkpoint verified + completed_at set means done; every other
    # combination (including an invalid one) refuses. The literal text is the partial
    # index predicate ``ix_restore_replays_incomplete``, so the planner can use it. The
    # parentheses are essential: an OR chain ANDed with a family filter must not bind
    # the filter to its last term only.
    # nosemgrep: avoid-sqlalchemy-text -- INCOMPLETE_SQL is a module constant
    return text(f"({INCOMPLETE_SQL})")  # type: ignore[return-value]


def replay_incomplete_predicate(family_id: Any | None = None) -> ColumnElement[bool]:
    """The ONE replay predicate (serving hook, readiness, ``assert_restore_ready``, the
    pending-erasure report decision). ``family_id=None`` checks any marker."""
    query = select(RestoreReplay.target_family_id).where(_incomplete())
    if family_id is not None:
        query = query.where(RestoreReplay.target_family_id == family_id)
    return query.exists()


def check_serving_gate(session: Session, connection: Connection) -> None:
    """Synchronous ``after_begin`` check on the transaction's own connection."""
    if _session_lease(session) is not None:
        return
    if connection.dialect.name == "postgresql":
        if not connection.execute(_SHARED_SQL, _LOCK_PARAMS).scalar():
            raise RestoreGateBusyError()
    if connection.execute(select(replay_incomplete_predicate())).scalar():
        raise RestoreReplayPendingError()


async def bounded_connection(session: AsyncSession) -> AsyncConnection:
    """The fence path's working-connection checkout, bounded by
    ``RESTORE_GATE_ADMISSION_SECONDS`` whatever the pool's own timeout (30 s in
    production). Only THIS path maps a checkout timeout to ``RestoreGateBusyError``;
    ordinary pool timeouts elsewhere keep their existing behaviour."""
    try:
        async with asyncio.timeout(RESTORE_GATE_ADMISSION_SECONDS):
            return await session.connection()
    except (TimeoutError, PoolTimeoutError):
        raise RestoreGateBusyError() from None


async def assert_restore_ready(
    session: AsyncSession, *, family_id: uuid.UUID | None = None
) -> None:
    """Explicit current check on the caller's working session (final-dispatch seams).

    Repeats the shared acquisition and the marker read even when an earlier transaction
    or identity-map object looked ready. Never caches across transactions.
    """
    with session.no_autoflush:
        connection = await bounded_connection(session)
        if connection.dialect.name == "postgresql" and _session_lease(session.sync_session) is None:
            if not await session.scalar(_SHARED_SQL, _LOCK_PARAMS):
                raise RestoreGateBusyError()
        if await session.scalar(select(replay_incomplete_predicate(family_id))):
            raise RestoreReplayPendingError()


def _is_lock_timeout(exc: DBAPIError) -> bool:
    for error in (exc.orig, getattr(exc.orig, "__cause__", None)):
        if getattr(error, "sqlstate", None) == _LOCK_TIMEOUT_SQLSTATE:
            return True
        if getattr(error, "pgcode", None) == _LOCK_TIMEOUT_SQLSTATE:
            return True
    return False


async def acquire_exclusive(connection: AsyncConnection) -> None:
    """Wait for the exclusive restore lock: ``RESTORE_EXCLUSIVE_ATTEMPTS`` bounded waits of
    ``RESTORE_EXCLUSIVE_WAIT_MS`` each, a fresh transaction per attempt. A lock timeout
    retries; exhaustion is ``RestoreGateBusyError``; any other error propagates."""
    for _ in range(RESTORE_EXCLUSIVE_ATTEMPTS):
        if not connection.in_transaction():
            await connection.begin()
        try:
            await connection.execute(
                # Semgrep: an integer constant; SET cannot take a bound parameter.
                # nosemgrep: avoid-sqlalchemy-text
                text(f"SET LOCAL lock_timeout = '{int(RESTORE_EXCLUSIVE_WAIT_MS)}ms'")
            )
            await connection.execute(_EXCLUSIVE_SQL, _LOCK_PARAMS)
            return
        except DBAPIError as exc:
            if not _is_lock_timeout(exc):
                raise
            await connection.rollback()
    raise RestoreGateBusyError()


def _working_bind() -> Any:
    bind = _db.SessionLocal.kw.get("bind")
    return bind if bind is not None else _db.engine


def _control_engine(bind: Any) -> AsyncEngine:
    """One slot, no overflow, one-second checkout: the only extra connection recovery uses."""
    from app.config import get_settings

    return create_async_engine(
        bind.url,
        echo=get_settings().sql_echo,
        pool_pre_ping=True,
        pool_size=1,
        max_overflow=0,
        pool_timeout=RESTORE_GATE_ADMISSION_SECONDS,
        connect_args=_db.connect_args(),
    )


@asynccontextmanager
async def recovery_scope(*, bind: Any | None = None) -> AsyncIterator[RecoveryLease]:
    """Exclusive restore/replay ownership for the current asyncio task.

    Same-task nesting reuses the live lease. PostgreSQL: a one-slot local admission, then
    one control connection holding the exclusive two-integer transaction lock across every
    working-session commit; disposed on exit, including BaseException. SQLite: refused
    unless the test-only gate is set, and then single-flight per process. ``bind`` names the
    database the restore writes to when it is not ``SessionLocal``'s (offline tools/tests).
    """
    global _active_lease
    reused = current_lease()
    if reused is not None:
        yield reused
        return
    if bind is None:
        bind = _working_bind()
    elif hasattr(bind, "engine"):
        bind = bind.engine
    if bind.dialect.name != "postgresql":
        if not _sqlite_offline_test_gate or _active_lease is not None:
            raise SQLiteRecoveryRefusedError()
        lease = RecoveryLease(_current_task())
        _active_lease = lease
        try:
            yield lease
        finally:
            lease.live = False
            if _active_lease is lease:
                _active_lease = None
        return
    if _active_lease is not None:
        raise RestoreGateBusyError()
    lease = RecoveryLease(_current_task())
    _active_lease = lease  # Reserved before the first await: one local slot.
    control: AsyncEngine | None = None
    connection: AsyncConnection | None = None
    try:
        control = _control_engine(bind)
        started = asyncio.get_running_loop().time()
        try:
            async with asyncio.timeout(RESTORE_GATE_ADMISSION_SECONDS):
                connection = await control.connect()
        except (TimeoutError, SQLAlchemyError, OSError) as exc:
            elapsed = asyncio.get_running_loop().time() - started
            logger.warning("restore gate connect refused (%s, %.2fs)", type(exc).__name__, elapsed)
            raise RestoreGateBusyError() from None
        try:
            await acquire_exclusive(connection)
        except (SQLAlchemyError, OSError) as exc:
            logger.warning("restore gate exclusive lock refused (%s)", type(exc).__name__)
            raise RestoreGateBusyError() from None
        lease.control = connection
        yield lease
    finally:
        lease.live = False
        if _active_lease is lease:
            _active_lease = None
        if connection is not None:
            try:
                await connection.rollback()
                await connection.close()
            except BaseException:  # noqa: BLE001 - uncertain cleanup: never reuse it
                await connection.invalidate()
        if control is not None:
            await control.dispose()


async def require_recovery_lease(session: AsyncSession) -> RecoveryLease:
    """Restore entrances refuse a caller without this task's live exclusive scope."""
    lease = current_lease()
    if lease is not None:
        return lease
    bind = session.bind if session.bind is not None else _working_bind()
    if bind.dialect.name != "postgresql" and not _sqlite_offline_test_gate:
        raise SQLiteRecoveryRefusedError()
    raise RecoveryScopeRequiredError()


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


async def mark_restore_pending(session: AsyncSession, *, family_id: uuid.UUID) -> uuid.UUID:
    """Upsert a fresh pending generation in the caller's restore transaction (no commit).

    A previous complete marker can never authorize a new restore: its generation,
    completion and error are replaced atomically with the restored rows.
    """
    await require_recovery_lease(session)
    generation = uuid.uuid4()
    now = _now()
    with session.no_autoflush:
        marker = await session.get(RestoreReplay, family_id, populate_existing=True)
    if marker is None:
        session.add(
            RestoreReplay(
                target_family_id=family_id,
                generation=generation,
                state="pending",
                checkpoint="restored",
                last_error=None,
                restored_at=now,
                updated_at=now,
                completed_at=None,
            )
        )
    else:
        marker.generation, marker.state, marker.checkpoint = generation, "pending", "restored"
        marker.last_error, marker.completed_at = None, None
        marker.restored_at = marker.updated_at = now
    await session.flush()
    return generation


async def mark_ledger_verification_pending() -> None:
    """Fence serving until the erasure ledger index is verified.

    Upserts a fresh pending generation for :data:`LEDGER_VERIFICATION_SENTINEL` through an
    ordinary session: tightening the fence needs no recovery lease (only completing a
    generation does). An already-fenced database refuses the session, which is the same
    outcome. ``resume_restore_replays`` continues it under the exclusive scope.
    """
    from app.services.erasure.ledger_index import LEDGER_VERIFICATION_SENTINEL

    now = _now()
    try:
        async with _db.SessionLocal() as session:
            await bounded_connection(session)
            marker = await session.get(
                RestoreReplay,
                LEDGER_VERIFICATION_SENTINEL,
                with_for_update=True,
                populate_existing=True,
            )
            if marker is None:
                session.add(
                    RestoreReplay(
                        target_family_id=LEDGER_VERIFICATION_SENTINEL,
                        generation=uuid.uuid4(),
                        state="pending",
                        checkpoint="restored",
                        last_error=None,
                        restored_at=now,
                        updated_at=now,
                        completed_at=None,
                    )
                )
            else:
                marker.generation, marker.state, marker.checkpoint = (
                    uuid.uuid4(),
                    "pending",
                    "restored",
                )
                marker.last_error, marker.completed_at = None, None
                marker.restored_at = marker.updated_at = now
            await session.commit()
    except RestoreReplayPendingError:
        return  # already fenced


async def verify_replay_complete(
    session: AsyncSession, *, family_id: uuid.UUID, generation: uuid.UUID
) -> None:
    """Completion proof from current state, never from a replay summary.

    The indexed erasure ledger verified complete and current by a fresh bounded pass
    (no history missing, nothing inconsistent), the same generation, and no
    unfinished request for the family or any unfinished replay request at all.
    """
    from app.services.erasure.ledger_index import (
        LedgerHistoryIncomplete,
        run_ledger_verification_pass,
    )

    try:
        progress = await run_ledger_verification_pass(_db.SessionLocal)
    except LedgerHistoryIncomplete:
        raise ReplayIncompleteError("replay_incomplete") from None
    except Exception:  # noqa: BLE001 - any index failure keeps the fence (class-only log)
        raise ReplayIncompleteError("ledger_unavailable") from None
    if not progress.complete:
        raise ReplayIncompleteError("replay_incomplete")
    marker = await session.get(RestoreReplay, family_id, populate_existing=True)
    if marker is None or marker.generation != generation:
        raise ReplayIncompleteError("replay_incomplete")
    blocking = await session.scalar(
        select(
            select(ErasureRequest.id)
            .where(
                or_(ErasureRequest.completed_at.is_(None), ErasureRequest.status != "completed"),
                or_(
                    ErasureRequest.target_family_id == family_id,
                    ErasureRequest.requested_via == "reapply",
                ),
            )
            .exists()
        )
    )
    if blocking:
        raise ReplayIncompleteError("replay_incomplete")


async def _set_marker(
    lease: RecoveryLease,
    family_id: uuid.UUID,
    generation: uuid.UUID,
    **values: Any,
) -> bool:
    async with _db.SessionLocal() as session:
        await bounded_connection(session)
        marker = await session.get(
            RestoreReplay, family_id, with_for_update=True, populate_existing=True
        )
        if marker is None or marker.generation != generation:
            await session.rollback()
            return False
        for key, value in values.items():
            setattr(marker, key, value)
        marker.updated_at = _now()
        await lease.ensure_control()
        await session.commit()
    return True


async def _replay_one(
    lease: RecoveryLease,
    family_id: uuid.UUID,
    generation: uuid.UUID,
    summaries: dict[uuid.UUID, Any] | None,
) -> bool:
    from app.services.erasure.ledger import reapply_erasures

    if not await _set_marker(
        lease, family_id, generation, state="running", checkpoint="restored", last_error=None
    ):
        return False
    try:
        await lease.ensure_control()
        # Re-run even when no mirror entry is missing: completed person history in the
        # database must be re-cut for the restored family (deliberately idempotent).
        summary = await reapply_erasures(restored_family_id=family_id)
    except RestoreGateBusyError:
        raise
    except Exception as exc:  # noqa: BLE001 - fixed error; class-only log, no PHI
        logger.warning("restore replay failed (%s)", type(exc).__name__)
        await _set_marker(lease, family_id, generation, state="failed", last_error="replay_failed")
        return False
    if summaries is not None:
        summaries[family_id] = summary
    await _set_marker(lease, family_id, generation, checkpoint="replayed")
    try:
        async with _db.SessionLocal() as session:
            await bounded_connection(session)
            await verify_replay_complete(session, family_id=family_id, generation=generation)
            marker = await session.get(
                RestoreReplay, family_id, with_for_update=True, populate_existing=True
            )
            if marker is None or marker.generation != generation:
                raise ReplayIncompleteError("replay_incomplete")
            now = _now()
            marker.state, marker.checkpoint, marker.last_error = "complete", "verified", None
            marker.completed_at = marker.updated_at = now
            await lease.ensure_control()
            # Completion is the LAST commit, still under the exclusive lease.
            await session.commit()
    except ReplayIncompleteError as exc:
        await _set_marker(lease, family_id, generation, state="failed", last_error=exc.code)
        return False
    return True


async def resume_restore_replays(*, summaries: dict[uuid.UUID, Any] | None = None) -> int:
    """Replay every unfinished generation under the exclusive scope.

    Returns the number of generations newly verified complete, not attempts. A crash-left
    ``running`` marker is reclaimed only because the exclusive gate proves no live owner.
    """
    async with recovery_scope() as lease:
        async with _db.SessionLocal() as session:
            # A saturated working pool is a bounded, typed refusal; the scope's finally
            # releases and disposes the control connection.
            await bounded_connection(session)
            pending = [
                (row.target_family_id, row.generation)
                for row in await session.execute(
                    select(RestoreReplay.target_family_id, RestoreReplay.generation)
                    .where(_incomplete())
                    .order_by(RestoreReplay.target_family_id)
                )
            ]
        completed = 0
        for family_id, generation in pending:
            if await _replay_one(lease, family_id, generation, summaries):
                completed += 1
        return completed


async def incomplete_restore_count() -> int:
    """Unfinished generations, read under the caller's recovery scope or offline."""
    from sqlalchemy import func

    async with _db.SessionLocal() as session:
        await bounded_connection(session)
        return int(
            await session.scalar(
                select(func.count()).select_from(RestoreReplay).where(_incomplete())
            )
            or 0
        )


async def prepare_database_replay(session: AsyncSession) -> tuple[uuid.UUID, ...]:
    """Raw-database recovery: a fresh pending generation for EVERY restored family.

    Snapshot ``complete`` markers are replaced too: an in-DB marker cannot prove that a
    database overwritten by a raw snapshot was replayed. The caller commits once.
    """
    from app.services.erasure.ledger_index import (
        LEDGER_VERIFICATION_SENTINEL,
        invalidate_verification,
    )

    await require_recovery_lease(session)
    # The database-local index checkpoint came back with the snapshot: it must never
    # certify that snapshot. Reset its walk and fence until a fresh verification.
    await invalidate_verification(session)
    await mark_restore_pending(session, family_id=LEDGER_VERIFICATION_SENTINEL)
    out: list[uuid.UUID] = []
    after: uuid.UUID | None = None
    while True:
        query = select(Family.id).order_by(Family.id).limit(500)
        if after is not None:
            query = query.where(Family.id > after)
        batch = list(await session.scalars(query))
        if not batch:
            break
        for family_id in batch:
            await mark_restore_pending(session, family_id=family_id)
            out.append(family_id)
        after = batch[-1]
    return tuple(out)


async def restore_status() -> list[dict[str, Any]]:
    """Operator view (``python -m app.cli restore-status``): every marker, its state and
    fixed ``last_error``, and the open requests that block its verification.

    Reads metadata through a plain session ON PURPOSE: ordinary sessions refuse while a
    generation is pending, which is exactly when an operator needs this. Read-only; ids,
    fixed states and timestamps only.
    """
    async with AsyncSession(bind=_working_bind(), expire_on_commit=False) as session:
        markers = list(
            await session.scalars(select(RestoreReplay).order_by(RestoreReplay.target_family_id))
        )
        blocking = list(
            (
                await session.execute(
                    select(
                        ErasureRequest.id,
                        ErasureRequest.target_family_id,
                        ErasureRequest.requested_via,
                        ErasureRequest.status,
                    ).where(
                        or_(
                            ErasureRequest.completed_at.is_(None),
                            ErasureRequest.status != "completed",
                        )
                    )
                )
            ).all()
        )
    out = []
    for marker in markers:
        complete = (
            marker.state == "complete"
            and marker.checkpoint == "verified"
            and marker.completed_at is not None
        )
        out.append(
            {
                "family_id": str(marker.target_family_id),
                "generation": str(marker.generation),
                "state": marker.state,
                "checkpoint": marker.checkpoint,
                "last_error": marker.last_error,
                "restored_at": marker.restored_at.isoformat() if marker.restored_at else None,
                "updated_at": marker.updated_at.isoformat() if marker.updated_at else None,
                "completed_at": marker.completed_at.isoformat() if marker.completed_at else None,
                "complete": complete,
                "blocking_requests": []
                if complete
                else [
                    {"id": str(row.id), "via": row.requested_via, "status": row.status}
                    for row in blocking
                    if row.target_family_id == marker.target_family_id
                    or row.requested_via == "reapply"
                ],
            }
        )
    return out
