"""Transaction-aware external blob writes.

A replacement must never lose the committed old bytes: the OLD ref is deleted only after
the owning root transaction commits (``file_scan.defer_file_blob_delete``, savepoint-aware).
This module adds the other half — a NEW ref put inside a transaction that then rolls back
is deleted again, so a refused or failed write leaves no stored bytes behind:

- :func:`stage_blob` puts the bytes and records ``(store, ref)`` against the current
  transaction/savepoint scopes;
- a root commit forgets them (they are referenced now);
- a rollback of the root, or of the savepoint that staged them, marks them abandoned;
- :func:`defer_blob_delete` queues a replaced OLD ref, released only by a root commit;
- :func:`settle_blob_writes` deletes abandoned and released refs with the store that wrote
  them (best effort, bounded), called by the owning adapter after its commit or rollback
  (``app.db.get_session`` does, and marks itself the owner);
- every OTHER session (worker, CLI, cron) settles automatically: its root commit/rollback
  schedules the same deletes as a tracked task on the running loop
  (:func:`drain_scheduled_settlements` waits for them).

A process death between the put and the rollback/commit can still leave an unreferenced
ciphertext object (a known crash-orphan residual, tracked as an issue): logical
quota counts only referenced rows, so it never inflates or reduces a family's charge.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from app.security.locks import transaction_scopes
from app.services.blobstore import BlobStore

logger = logging.getLogger("dossiermd.blob_mutation")

_STAGED = "blob_mutation_staged"
_ABANDONED = "blob_mutation_abandoned"
_DEFERRED = "blob_mutation_deferred"
_RELEASED = "blob_mutation_released"
_OWNER = "blob_mutation_owner_settles"
# Settlements scheduled for sessions whose owner never calls settle (workers, CLI, crons).
_SCHEDULED: set[asyncio.Task[None]] = set()
# One adapter call never stages more than a handful of objects; cap the cleanup anyway.
_SETTLE_MAX = 256


async def stage_blob(session: AsyncSession, *, store: BlobStore, ref: str, data: bytes) -> str:
    """Put ``data`` at ``ref`` and remember it for cleanup should the transaction roll back."""
    await store.put(ref, data)
    staged: dict[tuple[BlobStore, str], tuple[SessionTransaction, ...]] = session.info.setdefault(
        _STAGED, {}
    )
    staged[(store, ref)] = transaction_scopes(session.sync_session)
    return ref


def defer_blob_delete(session: AsyncSession, *, store: BlobStore, ref: str) -> None:
    """Delete a replaced OLD ref only once the root transaction commits; a rollback (of the
    root or of the savepoint that deferred it) keeps the committed old bytes readable."""
    deferred: dict[tuple[BlobStore, str], tuple[SessionTransaction, ...]] = session.info.setdefault(
        _DEFERRED, {}
    )
    deferred[(store, ref)] = transaction_scopes(session.sync_session)


@event.listens_for(Session, "after_commit")
def _forget_committed(session: Session) -> None:
    if not session.in_nested_transaction():
        session.info.pop(_STAGED, None)
        deferred = session.info.pop(_DEFERRED, None)
        if deferred:
            session.info.setdefault(_RELEASED, []).extend(deferred)
        _schedule(session)


@event.listens_for(Session, "after_soft_rollback")
def _abandon_rolled_back(session: Session, transaction: SessionTransaction) -> None:
    deferred = session.info.get(_DEFERRED)
    if deferred:
        if transaction.parent is None:
            session.info.pop(_DEFERRED, None)
            _schedule(session)
        else:
            for key, owners in list(deferred.items()):
                if transaction in owners:
                    del deferred[key]
    staged = session.info.get(_STAGED)
    if not staged:
        return
    abandoned: list[tuple[BlobStore, str]] = session.info.setdefault(_ABANDONED, [])
    if transaction.parent is None:
        abandoned.extend(staged)
        session.info.pop(_STAGED, None)
        _schedule(session)
        return
    for key, owners in list(staged.items()):
        if transaction in owners:
            abandoned.append(key)
            del staged[key]


async def settle_blob_writes(session: AsyncSession) -> None:
    """After the owning commit/rollback: delete the abandoned new refs and the old refs a
    COMMITTED replacement released. Never an old ref of a rolled-back replacement."""
    abandoned: list[tuple[BlobStore, str]] = session.info.pop(_ABANDONED, [])
    abandoned += session.info.pop(_RELEASED, [])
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
    After its ROOT commit or rollback, delete what it released or abandoned in a tracked task
    on the running loop (never before the commit; never an old ref of a rolled-back write).
    With no running loop the refs stay (the documented crash-orphan residual)."""
    if session.info.get(_OWNER):
        return
    pending: list[tuple[BlobStore, str]] = session.info.pop(_ABANDONED, [])
    pending += session.info.pop(_RELEASED, [])
    if not pending:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("blob settlement skipped: no running loop")
        return
    task = loop.create_task(_delete_all(pending[:_SETTLE_MAX]))
    _SCHEDULED.add(task)
    task.add_done_callback(_SCHEDULED.discard)


async def _delete_all(pending: list[tuple[BlobStore, str]]) -> None:
    for store, ref in pending:
        try:
            await store.delete(ref)
        except Exception:  # noqa: BLE001 - best effort; the crash-orphan residual covers it
            logger.warning("could not delete a released or abandoned blob")


async def drain_scheduled_settlements(timeout: float = 30.0) -> None:
    """Wait for background settlements (worker shutdown, CLI exit, tests)."""
    if not _SCHEDULED:
        return
    await asyncio.wait(set(_SCHEDULED), timeout=timeout)
