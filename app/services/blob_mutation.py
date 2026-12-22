"""Transaction-aware external blob writes.

A replacement must never lose the committed old bytes: the OLD ref is deleted only after
the owning root transaction commits (``file_scan.defer_file_blob_delete``, savepoint-aware).
This module adds the other half — a NEW ref put inside a transaction that then rolls back
is deleted again, so a refused or failed write leaves no stored bytes behind:

- :func:`stage_blob` puts the bytes and records ``(store, ref)`` against the current
  transaction/savepoint scopes;
- a root commit forgets them (they are referenced now);
- a rollback of the root, or of the savepoint that staged them, marks them abandoned;
- a rollback that follows a failed root COMMIT proves nothing: the server may have committed
  before the connection was lost. A tracked task then takes the family crypto lock (every
  staging writer holds it, so the COMMIT has ended by then) and deletes the ref only when no
  committed row names it. If it cannot tell, it keeps the file;
- :func:`defer_blob_delete` queues a replaced OLD ref, released only by a root commit;
- :func:`settle_blob_writes` deletes abandoned and released refs with the store that wrote
  them (best effort), called by the owning adapter after its commit or rollback
  (``app.db.get_session`` does, and marks itself the owner). It waits briefly; a slow store or a
  large batch finishes in a tracked task;
- every OTHER session (worker, CLI, cron) settles automatically: its root commit/rollback
  schedules the same deletes as a tracked task on the running loop
  (:func:`drain_scheduled_settlements` waits for them).

A process death between the put and the rollback/commit, or between a commit and the last delete
it released, a store that refuses the delete, or an outcome nobody could check, can still leave
an unreferenced ciphertext object (a known crash-orphan residual, tracked as an issue): logical
quota counts only referenced rows, so it never inflates or reduces a family's charge.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections import Counter
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, Session, SessionTransaction

from app.security.locks import acquire_family_crypto_lock, transaction_scopes
from app.security.rls import grant_session_rls_family
from app.services.blobstore import BACKEND_DB, BlobStore, blob_store_for

logger = logging.getLogger("dossiermd.blob_mutation")

_STAGED = "blob_mutation_staged"
_ABANDONED = "blob_mutation_abandoned"
_DEFERRED = "blob_mutation_deferred"
_RELEASED = "blob_mutation_released"
_OWNER = "blob_mutation_owner_settles"
_COMMITTING = "blob_mutation_committing"
# Settlements scheduled for sessions whose owner never calls settle (workers, CLI, crons).
_SCHEDULED: set[asyncio.Task[None]] = set()
# One adapter call never stages more than a handful of objects; cap the outcome checks anyway.
_OUTCOME_MAX = 256
# How long an owning adapter waits for its deletes before leaving them to the tracked task.
_SETTLE_WAIT_S = 5.0
# A store that fails this many deletes in a row is down: leave its other refs for the next try.
_STORE_DOWN_AFTER = 3
# The waits before trying again what failed; after the last try the refs are only logged.
_RETRY_PAUSES_S = (5.0, 60.0, 300.0)
# Bounds the wait for a pool connection, the family lock and the lookup after a failed commit.
_OUTCOME_TIMEOUT_S = 60.0


class _Deletes(Protocol):
    @property
    def backend(self) -> str: ...

    async def delete(self, ref: str) -> None: ...


@dataclass(frozen=True)
class _Unconfigured:
    """Stands for a backend a row names but the settings no longer do. It refuses every delete,
    so its refs are logged like any other failure, and only once the row's deletion commits."""

    backend: str

    async def delete(self, ref: str) -> None:
        raise RuntimeError("blob backend is not configured")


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
    staged: dict[tuple[_Deletes, str], _Staged] = session.info.setdefault(_STAGED, {})
    staged[(store, ref)] = _Staged(transaction_scopes(session.sync_session), family_id, column)
    return ref


def defer_blob_delete(session: AsyncSession, *, store: _Deletes, ref: str) -> None:
    """Delete a replaced OLD ref only once the root transaction commits; a rollback (of the
    root or of the savepoint that deferred it) keeps the committed old bytes readable."""
    deferred: dict[tuple[_Deletes, str], tuple[SessionTransaction, ...]] = session.info.setdefault(
        _DEFERRED, {}
    )
    deferred[(store, ref)] = transaction_scopes(session.sync_session)


def defer_row_blob_delete(session: AsyncSession, *, backend: str, ref: str | None) -> None:
    """Delete a deleted row's stored file, on the backend the row recorded, once the deletion
    commits. A no-op for "db" rows, whose bytes go with the row. Never before the commit: the
    store can be slow while the caller holds the family lock, and a rollback must keep the file
    its row still names. A backend that is not configured any more never keeps the row."""
    if backend == BACKEND_DB or not ref:
        return
    store: _Deletes
    try:
        store = blob_store_for(backend)
    except RuntimeError:
        store = _Unconfigured(backend)
    defer_blob_delete(session, store=store, ref=ref)


@event.listens_for(Session, "before_commit")
def _commit_attempted(session: Session) -> None:
    if not session.in_nested_transaction():
        session.info[_COMMITTING] = True


@event.listens_for(Session, "after_commit")
def _forget_committed(session: Session) -> None:
    if not session.in_nested_transaction():
        session.info.pop(_COMMITTING, None)
        session.info.pop(_STAGED, None)
        deferred = session.info.pop(_DEFERRED, None)
        if deferred:
            session.info.setdefault(_RELEASED, []).extend(deferred)
        _schedule(session)


@event.listens_for(Session, "after_soft_rollback")
def _abandon_rolled_back(session: Session, transaction: SessionTransaction) -> None:
    unknown = transaction.parent is None and session.info.pop(_COMMITTING, False)
    deferred = session.info.get(_DEFERRED)
    if deferred:
        if transaction.parent is None:
            session.info.pop(_DEFERRED, None)
            if unknown:
                for store, ref in deferred:
                    _log_unknown(store.backend, ref)
            _schedule(session)
        else:
            for key, owners in list(deferred.items()):
                if transaction in owners:
                    del deferred[key]
    staged: dict[tuple[_Deletes, str], _Staged] | None = session.info.get(_STAGED)
    if not staged:
        return
    if unknown:
        session.info.pop(_STAGED, None)
        _spawn(_delete_unreferenced(list(staged.items())[:_OUTCOME_MAX]))
        return
    abandoned: list[tuple[_Deletes, str]] = session.info.setdefault(_ABANDONED, [])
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
    """After the owning commit/rollback: delete the abandoned new refs and the old refs a
    COMMITTED replacement released. Never an old ref of a rolled-back replacement."""
    abandoned: list[tuple[_Deletes, str]] = session.info.pop(_ABANDONED, [])
    abandoned += session.info.pop(_RELEASED, [])
    tried = asyncio.Event()
    if abandoned and _spawn(_delete_all(abandoned, tried)) is not None:
        # The task outlives this wait, so neither a hanging store nor a cancelled request drops it.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(tried.wait(), _SETTLE_WAIT_S)


def mark_settle_owner(session: AsyncSession) -> None:
    """The caller settles this session itself (``app.db.get_session`` does, after its
    commit/rollback), so commit/rollback hooks do not schedule a background settlement."""
    session.info[_OWNER] = True


def _schedule(session: Session) -> None:
    """A worker/CLI/cron session has no owner that awaits ``settle_blob_writes``.
    After its ROOT commit or rollback, delete what it released or abandoned in a tracked task
    on the running loop (never before the commit; never an old ref of a rolled-back write).
    With no running loop the refs stay (the documented crash-orphan residual)."""
    if session.info.get(_OWNER):
        return
    pending: list[tuple[_Deletes, str]] = session.info.pop(_ABANDONED, [])
    pending += session.info.pop(_RELEASED, [])
    if pending:
        _spawn(_delete_all(pending))


def _spawn(settlement: Coroutine[Any, Any, None]) -> asyncio.Task[None] | None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        settlement.close()
        logger.warning("blob settlement skipped: no running loop")
        return None
    task = loop.create_task(settlement)
    _SCHEDULED.add(task)
    task.add_done_callback(_SCHEDULED.discard)
    return task


async def _delete_all(
    pending: list[tuple[_Deletes, str]], tried: asyncio.Event | None = None
) -> None:
    """Delete each ref, trying again what failed; ``tried`` is set after the first round."""
    left = dict.fromkeys(pending)
    try:
        for pause in (0.0, *_RETRY_PAUSES_S):
            await asyncio.sleep(pause)
            await _try_deletes(left)
            if tried is not None:
                tried.set()
            if not left:
                return
    finally:  # also when the process is stopping
        for store, ref in left:
            _log_kept(store.backend, ref)


async def _try_deletes(left: dict[tuple[_Deletes, str], None]) -> None:
    failed_in_a_row: Counter[str] = Counter()
    for store, ref in list(left):
        if failed_in_a_row[store.backend] >= _STORE_DOWN_AFTER:
            continue
        try:
            await store.delete(ref)
        except Exception:  # noqa: BLE001 - tried again, then logged
            failed_in_a_row[store.backend] += 1
            # Last in the next round, so files that never go do not keep the others.
            left[(store, ref)] = left.pop((store, ref))
        else:
            failed_in_a_row[store.backend] = 0
            del left[(store, ref)]


def _log_kept(backend: str, ref: str) -> None:
    # The ref is the only trace of the orphan: no row names it any more.
    logger.warning("could not delete the unreferenced blob %s:%s", backend, ref)


def _log_unknown(backend: str, ref: str) -> None:
    logger.warning(
        "a commit's outcome is unknown; the blob %s:%s may be unreferenced", backend, ref
    )


async def _delete_unreferenced(staged: list[tuple[tuple[_Deletes, str], _Staged]]) -> None:
    """After a commit that raised: delete each new ref only once its row is known not to
    exist. Any doubt keeps the file, since an orphan is harmless and a lost file is not."""
    import app.db as _db  # late-bind: the test harness rebinds SessionLocal

    left = dict(staged)  # not checked yet, or known to be unreferenced
    try:
        for (store, ref), entry in staged:
            try:
                async with asyncio.timeout(_OUTCOME_TIMEOUT_S), _db.SessionLocal() as fresh:
                    await grant_session_rls_family(fresh, entry.family_id)
                    await acquire_family_crypto_lock(fresh, entry.family_id, blocking=True)
                    referenced = await fresh.scalar(
                        select(entry.column).where(entry.column == ref).limit(1)
                    )
            except Exception:  # noqa: BLE001 - an unknown outcome keeps the file
                _log_unknown(store.backend, ref)
                del left[(store, ref)]
                continue
            if referenced is not None:
                del left[(store, ref)]
    except asyncio.CancelledError:  # the process is stopping
        for store, ref in left:
            _log_unknown(store.backend, ref)
        raise
    await _delete_all(list(left))


async def drain_scheduled_settlements(timeout: float = 30.0) -> None:
    """Wait for background settlements (server and worker shutdown, CLI exit, tests), then stop
    those still running, which log the files they leave."""
    if not _SCHEDULED:
        return
    _, running = await asyncio.wait(set(_SCHEDULED), timeout=timeout)
    for task in running:
        task.cancel()
    await asyncio.gather(*running, return_exceptions=True)
