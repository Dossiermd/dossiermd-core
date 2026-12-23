"""Per-family crypto-state mutual exclusion (Postgres advisory transaction locks).

Operations that rewrite a family's ciphertext corpus — DEK rotation, measurement
chunk compaction, chunk rewrites — must not interleave: a chunk encrypted under a
DEK that rotation is retiring, with its source rows already deleted, is
unrecoverable. All such writers take the SAME per-family advisory xact lock, so
at most one is in flight per family instance-wide. The lock releases automatically
at commit/rollback (``pg_advisory_xact_lock`` semantics). Read-only search snapshots
use the same key in shared mode, so readers coexist while excluding writers.
A shared lock cannot be upgraded into an encryption lease.

Dialect-guarded like the demo seeder's ``acquire_demo_lock``: a no-op
returning True on SQLite, where the single-connection test harness cannot race.
Note the demo precedent is the *blocking* variant — callers here choose:
``blocking=False`` (compaction/rotation: skip or surface "busy — retry" rather
than queueing into the 10s lock_timeout) or ``blocking=True`` (a user-facing
chunk edit: wait briefly for a compaction group txn to finish).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from typing import Any, Final

from fastapi import HTTPException
from sqlalchemy import Result, Uuid, bindparam, event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import ORMExecuteState, Session, SessionTransaction

# The restore/replay fence uses PostgreSQL's separate TWO-INTEGER
# advisory namespace, so it can never collide with the hashed bigint keys above/elsewhere
# (family crypto, demo, email, repair, cost, invitation, startup migration). Ordinary
# transactions take it SHARED; only the exclusive restore/replay coordinator takes it
# EXCLUSIVE. ``(7400, 1)`` is the database bootstrap script's; never reuse either pair.
RESTORE_REPLAY_LOCK_KEY: Final[tuple[int, int]] = (7400, 2)
# The erasure ledger index writer lease: one transaction at a time appends a page,
# moves the external head and updates the index cache/checkpoint. Same two-integer
# namespace as the restore fence; never reuse a pair for another purpose.
ERASURE_INDEX_LOCK_KEY: Final[tuple[int, int]] = (7400, 4)
# Regional backup capture versus DEK rotation (app/backup/regional.py): rotation re-encrypts
# stored files to NEW refs and deletes the old ones after commit, so a capture whose snapshot
# lists the old refs would find them gone. Both take this SESSION lock for their whole run, on
# a connection of their own; ordinary requests never take it. Same two-integer namespace.
BACKUP_CAPTURE_LOCK_KEY: Final[tuple[int, int]] = (7400, 5)


@asynccontextmanager
async def backup_capture_lock(bind: AsyncEngine, *, shared: bool = False) -> AsyncIterator[bool]:
    """Try :data:`BACKUP_CAPTURE_LOCK_KEY` on a dedicated connection, never waiting: yields
    True while held, False when another holder has it. ``shared`` holders exclude a capture but
    not each other. SQLite (tests, one writer) has no
    advisory locks: True without a connection."""
    if bind.dialect.name != "postgresql":
        yield True
        return
    params = {"a": BACKUP_CAPTURE_LOCK_KEY[0], "b": BACKUP_CAPTURE_LOCK_KEY[1]}
    mode = "_shared" if shared else ""
    async with bind.connect() as conn:
        held = bool(await conn.scalar(text(f"SELECT pg_try_advisory_lock{mode}(:a, :b)"), params))
        await conn.commit()
        if not held:
            yield False
            return
        try:
            yield True
        finally:
            try:
                await conn.execute(text(f"SELECT pg_advisory_unlock{mode}(:a, :b)"), params)
                await conn.commit()
            except BaseException:
                # Dropping the connection releases the lock too.
                await conn.invalidate()
                raise


class FamilyAccessChanged(HTTPException):
    """The family set changed while a complete egress freeze was being taken.

    A 409 retry hint for the signed-in member who triggered it. A public capability holder
    must never see it: the public resolvers map this class, and only this class,
    to the uniform link-unavailable answer. Authenticated paths keep the 409 unchanged.
    """

    def __init__(self) -> None:
        super().__init__(409, "Your family access changed. Please try again.")


class FamilyBusy(HTTPException):
    """The complete egress freeze hit the lock timeout (409 + Retry-After for a signed-in member).

    Public capability holders get the same 503 + Retry-After the work lease uses instead
    (``share_link.uniform_link_refusal`` and the ``/capabilities`` adapters); authenticated
    paths keep the 409 unchanged.
    """

    def __init__(self) -> None:
        super().__init__(
            409, "Your family is busy. Please try again.", headers={"Retry-After": "1"}
        )


class FamilyKeyChangeRunning(FamilyBusy):
    """The family's keys are being changed. 503, so a phone treats it like an unreachable server
    (it shows its saved copy and keeps new entries queued) instead of waiting on the lock. A
    :class:`FamilyBusy`, so a public link answers it the same uniform way."""

    def __init__(self) -> None:
        HTTPException.__init__(
            self,
            503,
            {
                "code": "family_key_change_running",
                "message": (
                    "Your family's keys are being changed. Please try again in a few minutes."
                ),
            },
            headers={"Retry-After": "30"},
        )


# deadlock_detected, and lock_not_available (a NOWAIT refusal or lock_timeout).
_LOCK_CLASH_SQLSTATES: Final = frozenset({"40P01", "55P03"})


@asynccontextmanager
async def lock_clash_as(session: AsyncSession, refusal: HTTPException) -> AsyncIterator[None]:
    """Answer ``refusal`` when the block loses a row or advisory lock to another request.

    The transaction is rolled back first, so nothing was written and a retry is safe. The
    block must include its commit. Any other database error passes through unchanged.
    """
    try:
        yield
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) not in _LOCK_CLASH_SQLSTATES:
            raise
        await session.rollback()
        raise refusal from None


_HELD = "family_crypto_locks"
_READ_HELD = "family_crypto_read_locks"
_LEASES = "family_crypto_leases"
_TARGET_LOCKS = "crypto_target_locked"


def transaction_scopes(session: Session) -> tuple[SessionTransaction, ...]:
    scope = session.get_nested_transaction() or session.get_transaction()
    scopes = []
    while scope is not None:
        scopes.append(scope)
        scope = scope.parent
    return tuple(scopes)


@event.listens_for(Session, "do_orm_execute", retval=True)
def _track_target_lock(state: ORMExecuteState) -> Result[Any]:
    result = state.invoke_statement()
    if getattr(state.statement, "_for_update_arg", None) is not None:
        state.session.info.setdefault(_TARGET_LOCKS, []).append(transaction_scopes(state.session))
    return result


@event.listens_for(Session, "after_transaction_end")
def _end_crypto_transaction(session: Session, transaction: SessionTransaction) -> None:
    if transaction.parent is None:
        for cipher in session.info.pop(_LEASES, []):
            cipher.close()
        session.info.pop(_HELD, None)
        session.info.pop(_READ_HELD, None)
        session.info.pop(_TARGET_LOCKS, None)


@event.listens_for(Session, "after_soft_rollback")
def _rollback_crypto_scope(session: Session, transaction: SessionTransaction) -> None:
    target_locks = session.info.get(_TARGET_LOCKS, [])
    target_locks[:] = [scopes for scopes in target_locks if transaction not in scopes]
    for cipher in session.info.get(_LEASES, []):
        if transaction in cipher._lease.scopes:
            cipher.close()
    for key in (_HELD, _READ_HELD):
        held = session.info.get(key, {})
        for family_id, scopes in list(held.items()):
            if transaction in scopes:
                del held[family_id]


async def acquire_family_crypto_locks(
    session: AsyncSession, family_ids: Iterable[uuid.UUID]
) -> None:
    for family_id in sorted(set(family_ids), key=str):
        await acquire_family_crypto_lock(session, family_id, blocking=True)


async def _wait_unless_keys_change(session: AsyncSession, family_id: uuid.UUID, lock: str) -> None:
    """Wait for the family's advisory lock, or refuse at once while a key change holds it: that
    can take minutes, and every waiting request would keep a pooled connection."""
    running = "SELECT 1 FROM family_key_changes WHERE family_id = :family_id AND status = 'running'"
    params: dict[str, object] = {"family_id": family_id}
    if session.get_bind().dialect.name == "postgresql":
        # One statement: PostgreSQL checks the condition before it calls the lock function.
        statement = f"SELECT {lock}(hashtext(:key)) WHERE NOT EXISTS ({running})"
        params["key"] = f"dm_family_crypto:{family_id}"
    else:
        statement = f"SELECT 1 WHERE NOT EXISTS ({running})"
    query = text(statement).bindparams(bindparam("family_id", type_=Uuid()))
    free = (await session.execute(query, params)).first() is not None
    if not free:
        raise FamilyKeyChangeRunning()


async def acquire_family_crypto_lock(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    blocking: bool = False,
    for_key_change: bool = False,
) -> bool:
    """Take the family's crypto advisory xact lock. Returns False only when
    ``blocking=False`` and another holder has it (skip this family, retry later). A blocking
    call raises :class:`FamilyKeyChangeRunning` while the family's keys change, except for the
    key change itself (``for_key_change``)."""
    with session.no_autoflush:
        if not session.in_transaction():
            await session.begin()
        held = session.info.setdefault(_HELD, {})
        if family_id in held:
            return True
        if session.info.get(_READ_HELD):
            raise RuntimeError(
                "family crypto read lock cannot be upgraded; start a new transaction"
            )
        if any(str(existing) > str(family_id) for existing in held):
            raise RuntimeError("family crypto locks must be acquired in sorted order")
        bind = session.bind
        got = True
        if blocking and not for_key_change:
            await _wait_unless_keys_change(session, family_id, "pg_advisory_xact_lock")
        elif bind is not None and bind.dialect.name == "postgresql":
            key = f"dm_family_crypto:{family_id}"
            if blocking:
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key}
                )
            else:
                got = bool(
                    await session.scalar(
                        text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"), {"key": key}
                    )
                )
        if got:
            held[family_id] = transaction_scopes(session.sync_session)
        return got


async def acquire_family_crypto_read_lock(session: AsyncSession, family_id: uuid.UUID) -> None:
    """Freeze one read-only family snapshot without serializing other readers.

    Uses the writer's advisory key, but never grants an encryption lease. Complete the
    transaction before a later write; lock upgrades could deadlock concurrent readers.
    """
    with session.no_autoflush:
        if not session.in_transaction():
            await session.begin()
        held = session.info.setdefault(_READ_HELD, {})
        writers = session.info.get(_HELD, {})
        if family_id in held or family_id in writers:
            return
        if any(str(existing) > str(family_id) for existing in {*held, *writers}):
            raise RuntimeError("family crypto locks must be acquired in sorted order")
        await _wait_unless_keys_change(session, family_id, "pg_advisory_xact_lock_shared")
        held[family_id] = transaction_scopes(session.sync_session)
