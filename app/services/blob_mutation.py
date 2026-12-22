"""Transaction-aware external blob writes.

An OLD ref, of a row that is replaced or deleted, goes only once the owning root transaction
commits: :func:`defer_blob_delete` queues it as a ``blob_deletes`` row in that transaction, and the
worker (:func:`run_due_blob_deletes`) deletes the file, trying again until the store accepts.

A NEW ref put inside a transaction that then rolls back is deleted again, so a refused or failed
write leaves no stored bytes behind:

- :func:`stage_blob` puts the bytes and records ``(store, ref)`` against the current
  transaction/savepoint scopes;
- a root commit forgets them (they are referenced now);
- a rollback of the root, or of the savepoint that staged them, marks them abandoned;
- a rollback that follows a failed root COMMIT proves nothing: the server may have committed
  before the connection was lost. A tracked task then takes the family crypto lock (every
  staging writer holds it, so the COMMIT has ended by then) and deletes the ref only when no
  committed row names it. If it cannot tell, it keeps the file;
- :func:`settle_blob_writes` deletes abandoned refs with the store that wrote them (best effort,
  bounded), called by the owning adapter after its commit or rollback
  (``app.db.get_session`` does, and marks itself the owner);
- every OTHER session (worker, CLI, cron) settles automatically: its root commit/rollback
  schedules the same deletes as a tracked task on the running loop
  (:func:`drain_scheduled_settlements` waits for them).

A process death between the put and the rollback/commit, or an outcome nobody could check,
can still leave an unreferenced ciphertext object (a known crash-orphan residual, tracked as an
issue): logical quota counts only referenced rows, so it never inflates or reduces a family's
charge.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import time
import uuid
from collections import Counter
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, event, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, Session, SessionTransaction

from app.models.blob_delete import BlobDelete
from app.security.locks import acquire_family_crypto_lock, transaction_scopes
from app.security.rls import grant_session_rls_family
from app.services.blobstore import BACKEND_DB, BlobStore, blob_store_for
from app.services.erasure.outbox import backoff

logger = logging.getLogger("dossiermd.blob_mutation")

_STAGED = "blob_mutation_staged"
_ABANDONED = "blob_mutation_abandoned"
_OWNER = "blob_mutation_owner_settles"
_COMMITTING = "blob_mutation_committing"
# Settlements scheduled for sessions whose owner never calls settle (workers, CLI, crons).
_SCHEDULED: set[asyncio.Task[None]] = set()
# One adapter call never stages more than a handful of objects; cap the cleanup anyway.
_SETTLE_MAX = 256
# Bounds the wait for a pool connection, the family lock and the lookup after a failed commit.
_OUTCOME_TIMEOUT_S = 60.0
_DELETE_BATCH = 100
# One pass of the queue stops here, before the next minute's pass starts.
_DELETE_PASS_S = 45.0
# A store that fails this many deletes in a row is down: leave its other files for a later pass.
_STORE_DOWN_AFTER = 3
# How long a claimed file is left to the pass that claimed it; well over one pass and one slow call.
_DELETE_CLAIM = datetime.timedelta(minutes=5)
# A file still there this long after its row is gone is logged as an error, not a warning.
_DELETE_ALARM_AFTER = datetime.timedelta(days=1)


@dataclass(frozen=True)
class _Staged:
    scopes: tuple[SessionTransaction, ...]
    family_id: uuid.UUID
    column: InstrumentedAttribute[Any]


async def stage_blob(
    session: AsyncSession,
    *,
    store: BlobStore,
    ref: str,
    data: bytes,
    family_id: uuid.UUID,
    column: InstrumentedAttribute[Any],
) -> str:
    """Put ``data`` at ``ref`` and remember it for cleanup should the transaction roll back.

    The caller holds ``family_id``'s crypto lock and stores ``ref`` in ``column``: after a
    commit whose outcome is unknown, that is where a committed reference is looked for."""
    await store.put(ref, data)
    staged: dict[tuple[BlobStore, str], _Staged] = session.info.setdefault(_STAGED, {})
    staged[(store, ref)] = _Staged(transaction_scopes(session.sync_session), family_id, column)
    return ref


def defer_blob_delete(session: AsyncSession, *, backend: str, ref: str | None) -> None:
    """Queue the file of a replaced or deleted row, on the backend the row recorded, in the
    caller's own transaction: a rollback (of the root or of a savepoint) keeps the file its row
    still names, and a commit makes the delete certain. A no-op for "db" rows, whose bytes go
    with the row. The store is never called here: it can be slow while the family lock is held."""
    if backend != BACKEND_DB and ref:
        session.add(BlobDelete(backend=backend, ref=ref))


@event.listens_for(Session, "before_commit")
def _commit_attempted(session: Session) -> None:
    if not session.in_nested_transaction():
        session.info[_COMMITTING] = True


@event.listens_for(Session, "after_commit")
def _forget_committed(session: Session) -> None:
    if not session.in_nested_transaction():
        session.info.pop(_COMMITTING, None)
        session.info.pop(_STAGED, None)
        _schedule(session)


@event.listens_for(Session, "after_soft_rollback")
def _abandon_rolled_back(session: Session, transaction: SessionTransaction) -> None:
    unknown = transaction.parent is None and session.info.pop(_COMMITTING, False)
    staged: dict[tuple[BlobStore, str], _Staged] | None = session.info.get(_STAGED)
    if not staged:
        return
    if unknown:
        session.info.pop(_STAGED, None)
        _spawn(_delete_unreferenced(list(staged.items())[:_SETTLE_MAX]))
        return
    abandoned: list[tuple[BlobStore, str]] = session.info.setdefault(_ABANDONED, [])
    if transaction.parent is None:
        abandoned.extend(staged)
        session.info.pop(_STAGED, None)
        _schedule(session)
        return
    for key, entry in list(staged.items()):
        if transaction in entry.scopes:
            abandoned.append(key)
            del staged[key]


async def settle_blob_writes(session: AsyncSession) -> None:
    """After the owning commit/rollback: delete the abandoned new refs."""
    abandoned: list[tuple[BlobStore, str]] = session.info.pop(_ABANDONED, [])
    for store, ref in abandoned[:_SETTLE_MAX]:
        try:
            await store.delete(ref)
        except Exception:  # noqa: BLE001 - best effort; the crash-orphan residual covers it
            logger.warning("could not delete an abandoned blob")


def mark_settle_owner(session: AsyncSession) -> None:
    """The caller settles this session itself (``app.db.get_session`` does, after its
    commit/rollback), so commit/rollback hooks do not schedule a background settlement."""
    session.info[_OWNER] = True


def _schedule(session: Session) -> None:
    """A worker/CLI/cron session has no owner that awaits ``settle_blob_writes``.
    After its ROOT commit or rollback, delete what it abandoned in a tracked task on the running
    loop.
    With no running loop the refs stay (the documented crash-orphan residual)."""
    if session.info.get(_OWNER):
        return
    pending: list[tuple[BlobStore, str]] = session.info.pop(_ABANDONED, [])
    if pending:
        _spawn(_delete_all(pending[:_SETTLE_MAX]))


def _spawn(settlement: Coroutine[Any, Any, None]) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        settlement.close()
        logger.warning("blob settlement skipped: no running loop")
        return
    task = loop.create_task(settlement)
    _SCHEDULED.add(task)
    task.add_done_callback(_SCHEDULED.discard)


async def _delete_all(pending: list[tuple[BlobStore, str]]) -> None:
    for store, ref in pending:
        try:
            await store.delete(ref)
        except Exception:  # noqa: BLE001 - best effort; the crash-orphan residual covers it
            logger.warning("could not delete an abandoned blob")


async def _delete_unreferenced(staged: list[tuple[tuple[BlobStore, str], _Staged]]) -> None:
    """After a commit that raised: delete each new ref only once its row is known not to
    exist. Any doubt keeps the file, since an orphan is harmless and a lost file is not."""
    import app.db as _db  # late-bind: the test harness rebinds SessionLocal

    for (store, ref), entry in staged:
        try:
            async with asyncio.timeout(_OUTCOME_TIMEOUT_S), _db.SessionLocal() as fresh:
                await grant_session_rls_family(fresh, entry.family_id)
                await acquire_family_crypto_lock(fresh, entry.family_id, blocking=True)
                referenced = await fresh.scalar(
                    select(entry.column).where(entry.column == ref).limit(1)
                )
        except Exception:  # noqa: BLE001 - an unknown outcome keeps the file
            logger.warning("could not establish a commit's outcome; new blob kept")
            continue
        if referenced is None:
            await _delete_all([(store, ref)])


async def drain_scheduled_settlements(timeout: float = 30.0) -> None:
    """Wait for background settlements (worker shutdown, CLI exit, tests)."""
    if not _SCHEDULED:
        return
    await asyncio.wait(set(_SCHEDULED), timeout=timeout)


async def run_due_blob_deletes(*, now: datetime.datetime | None = None) -> int:
    """Delete the queued files that are due; return how many went.

    A batch is claimed in a commit of its own, so no connection or lock is held while a store is
    called, and what an interrupted pass did not finish comes back when its claim runs out.
    Deleting a file twice is harmless: refs are never used again. A row goes only after its file;
    a file that will not go is tried again, up to hourly, without end."""
    import app.db as _db  # late-bind: the test harness rebinds SessionLocal

    stop_at = time.monotonic() + _DELETE_PASS_S
    failed_in_a_row: Counter[str] = Counter()
    gone = 0
    while time.monotonic() < stop_at:
        down = [b for b, failed in failed_in_a_row.items() if failed >= _STORE_DOWN_AFTER]
        at = now or datetime.datetime.now(datetime.UTC)
        async with _db.SessionLocal() as session:
            batch = (
                await session.execute(
                    select(
                        BlobDelete.id,
                        BlobDelete.backend,
                        BlobDelete.ref,
                        BlobDelete.attempts,
                        (BlobDelete.created_at < at - _DELETE_ALARM_AFTER).label("overdue"),
                    )
                    .where(BlobDelete.next_attempt_at <= at, BlobDelete.backend.not_in(down))
                    # Files that never go come last, so they do not keep the others.
                    .order_by(BlobDelete.attempts, BlobDelete.next_attempt_at)
                    .limit(_DELETE_BATCH)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            if not batch:
                break
            await session.execute(
                update(BlobDelete)
                .where(BlobDelete.id.in_([row.id for row in batch]))
                .values(next_attempt_at=at + _DELETE_CLAIM)
            )
            await session.commit()
        deleted, failed = [], []
        for row in batch:
            if failed_in_a_row[row.backend] >= _STORE_DOWN_AFTER or time.monotonic() >= stop_at:
                continue
            try:
                await blob_store_for(row.backend).delete(row.ref)
            except Exception as exc:  # noqa: BLE001 - also a backend no longer configured
                failed_in_a_row[row.backend] += 1
                failed.append(row)
                logger.log(
                    logging.ERROR if row.overdue else logging.WARNING,
                    "could not delete the stored file %s:%s (%s); it stays queued",
                    row.backend,
                    row.ref,
                    type(exc).__name__,
                )
            else:
                failed_in_a_row[row.backend] = 0
                deleted.append(row.id)
        async with _db.SessionLocal() as session:
            await session.execute(delete(BlobDelete).where(BlobDelete.id.in_(deleted)))
            for row in failed:
                attempts = row.attempts + 1
                await session.execute(
                    update(BlobDelete)
                    .where(BlobDelete.id == row.id)
                    .values(attempts=attempts, next_attempt_at=at + backoff(attempts))
                )
            await session.commit()
        gone += len(deleted)
    return gone
