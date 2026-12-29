"""Stored files follow their row's transaction.

A file store has no transactions, so both directions go through the ``blob_deletes`` queue, which
does:

- a NEW file (:func:`stage_blob`) is queued for deletion in a commit of its own before it is
  written, and taken off the queue in the caller's transaction. Only a commit keeps it. After a
  rollback (of the root or a savepoint), a crash, or a commit that never landed, the row is still
  there and the worker deletes the file;
- the OLD file of a replaced or deleted row (:func:`defer_blob_delete`) is queued in the caller's
  transaction, so it goes only once that commits.

The worker (:func:`run_due_blob_deletes`) tries again until the store accepts.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import time
import uuid
from collections import Counter
from collections.abc import Mapping
from functools import lru_cache
from typing import IO, Any

from sqlalchemy import URL, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.models.blob_delete import BlobDelete
from app.services.blobstore import BACKEND_DB, BlobStore, blob_store_for
from app.services.erasure.outbox import backoff

logger = logging.getLogger("dossiermd.blob_mutation")

_DELETE_BATCH = 100
# One pass of the queue stops here, before the next minute's pass starts.
_DELETE_PASS_S = 45.0
# A store that fails this many deletes in a row is down: leave its other files for a later pass.
_STORE_DOWN_AFTER = 3
# How long a claimed file is left to the pass that claimed it; well over one pass and one slow call.
_DELETE_CLAIM = datetime.timedelta(minutes=5)
# A file still there this long after its row is gone is logged as an error, not a warning.
_DELETE_ALARM_AFTER = datetime.timedelta(days=1)


# How long a new file may take to be written before the worker takes it for abandoned.
_STAGE_HOLD = datetime.timedelta(hours=1)
# Fewer than the threads a one-processor server has for every blocking call (5).
_WRITES_AT_ONCE = 3
# A connection of their own, one at a time: a request that holds one from the pool must not wait
# there for a second, or enough uploads at once would block each other. It comes on top of the
# pool in every process (size-your-server.md counts it).
_HOLD_SLOTS = asyncio.Semaphore(1)


@lru_cache(maxsize=1)
def _hold_engine(url: URL) -> AsyncEngine:
    from app.db import connect_args

    return create_async_engine(url, poolclass=NullPool, connect_args=connect_args())


async def _queue_apart(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    """Commit these queue rows now, whatever becomes of ``session``'s transaction."""
    engine = _hold_engine(session.get_bind().engine.url)
    async with _HOLD_SLOTS, engine.begin() as conn:
        await conn.execute(insert(BlobDelete), rows)


async def stage_blob(
    session: AsyncSession, *, store: BlobStore, ref: str, data: bytes | IO[bytes]
) -> str:
    """Write a new file that stays only if ``session``'s transaction commits.

    ``ref`` must be fresh (``new_ref``): one used before may still be queued. SQLite (tests, one
    connection) cannot commit apart, so there an abandoned file stays."""
    await stage_blobs(session, store=store, files={ref: data})
    return ref


async def stage_blobs(
    session: AsyncSession, *, store: BlobStore, files: Mapping[str, bytes | IO[bytes]]
) -> None:
    """:func:`stage_blob` for several files (ref to contents), a few written at the same time."""
    waiting = iter(files.items())
    failures: list[BaseException] = []

    async def put_some() -> None:
        for ref, data in waiting:
            if failures:
                return
            try:
                await store.put(ref, data)
            except Exception as exc:  # noqa: BLE001 - raised below
                failures.append(exc)

    async def put_all() -> None:
        # After a failure no other write starts, and those under way end before it is raised.
        await asyncio.gather(*(put_some() for _ in range(min(_WRITES_AT_ONCE, len(files)))))
        if failures:
            raise failures[0]

    if session.get_bind().dialect.name != "postgresql":
        await put_all()
        return
    due = datetime.datetime.now(datetime.UTC) + _STAGE_HOLD
    rows = [
        {"id": uuid.uuid4(), "backend": store.backend, "ref": ref, "next_attempt_at": due}
        for ref in files
    ]
    await _queue_apart(session, rows)
    await put_all()
    with session.no_autoflush:
        kept = await session.execute(
            delete(BlobDelete).where(
                BlobDelete.id.in_([row["id"] for row in rows]),
                # Unclaimed: a claim moves the time, and its delete may already be under way.
                BlobDelete.attempts == 0,
                BlobDelete.next_attempt_at == due,
            )
        )
    if kept.rowcount != len(rows):  # type: ignore[attr-defined]  # CursorResult, not Result
        # The worker may have run before the write ended, so the files can be there again.
        await _queue_apart(session, [row | {"id": uuid.uuid4()} for row in rows])
        raise TimeoutError("storing a file took too long")


def defer_blob_delete(session: AsyncSession, *, backend: str, ref: str | None) -> None:
    """Queue the file of a replaced or deleted row, on the backend the row recorded, in the
    caller's own transaction: a rollback (of the root or of a savepoint) keeps the file its row
    still names, and a commit makes the delete certain. A no-op for "db" rows, whose bytes go
    with the row. The store is never called here: it can be slow while the family lock is held."""
    if backend != BACKEND_DB and ref:
        session.add(BlobDelete(backend=backend, ref=ref))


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
