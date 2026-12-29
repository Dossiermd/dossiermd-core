"""Async database engine and session management.

The API and the ARQ worker run as **separate processes**, so each imports this module
fresh and gets its *own* engine + connection pool. We size those pools per-role
(``DM_DB_ROLE`` / ``DM_DB_POOL_SIZE`` differ per container) so api + worker together stay
under Postgres ``max_connections`` and a busy worker can never starve the API of
connections — the failure mode that took down login once.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import PurePath
from typing import Any

import anyio
from sqlalchemy import Connection, event
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, SessionTransaction

from app.config import get_settings
from app.security.rls import grant_session_rls_family as grant_session_rls_family

logger = logging.getLogger(__name__)

_settings = get_settings()

_APPLICATION_NAME_MAX = 63  # Postgres NAMEDATALEN - 1


def application_name(role: str, *, main_module: str | None, argv: Sequence[str]) -> str:
    """This process's ``pg_stat_activity`` name.

    ``db.unknown_connection`` flags any name outside
    ``app.services.secops.constants.EXPECTED_DB_APPS``, so a new value goes there too.
    """
    if main_module == "app.cli" or (argv and PurePath(argv[0]).name == "dossiermd"):
        return "dm-cli"
    return f"dm-{role}"[:_APPLICATION_NAME_MAX]


def _process_application_name() -> str:
    spec = getattr(sys.modules.get("__main__"), "__spec__", None)
    return application_name(
        _settings.db_role, main_module=spec.name if spec else None, argv=sys.argv
    )


def _server_settings(name: str | None = None) -> dict[str, str]:
    """Per-connection Postgres GUCs that make the pool resilient and name the process.

    - ``application_name``: ``name``, else this process's own (``application_name``).
    - ``lock_timeout``: a statement waiting on a row lock aborts instead of pinning a pooled
      connection for the full pool timeout (the notifications pile-up failure mode).
    - ``idle_in_transaction_session_timeout``: reaps a transaction left open by a request
      cancelled mid-flight (``CancelledError`` is a ``BaseException``), so an orphan can't
      hold locks/a connection forever. Sized above the slowest legitimate in-txn gap
      (the assistant LLM call is committed-around, bulk imports commit per batch).
    """
    s = {"application_name": name or _process_application_name()}
    if _settings.db_lock_timeout_ms > 0:
        s["lock_timeout"] = str(_settings.db_lock_timeout_ms)
    if _settings.db_idle_in_txn_timeout_ms > 0:
        s["idle_in_transaction_session_timeout"] = str(_settings.db_idle_in_txn_timeout_ms)
    return s


def connect_args(application_name: str | None = None) -> dict[str, object]:
    """asyncpg connect args shared by the app engine AND the Alembic migration engine
    (``migrations/env.py``), so both talk to the DB identically.

    Carries the resilience GUCs (``_server_settings``) and, when ``DM_DB_SSL`` is set, the
    TLS mode a managed Postgres mandates — asyncpg takes the libpq sslmode string
    (``require`` / ``verify-full`` / …) directly as its ``ssl`` arg. Empty ``db_ssl`` (the
    local/compose default) adds nothing, so unencrypted local connections are unchanged.
    """
    args: dict[str, object] = {"server_settings": _server_settings(application_name)}
    if _settings.db_ssl:
        args["ssl"] = _settings.db_ssl
    return args


engine = create_async_engine(
    _settings.database_url,
    # NOT _settings.debug: echo logs bound params (ciphertext, password hashes, PHI).
    echo=_settings.sql_echo,
    pool_pre_ping=True,
    pool_size=_settings.db_pool_size,
    max_overflow=_settings.db_max_overflow,
    pool_timeout=_settings.db_pool_timeout,
    connect_args=connect_args(),
)


class RestoreGuardedSession(Session):
    """Every application transaction passes the restore/replay fence.

    ``after_begin`` takes the shared restore lock (PostgreSQL) and reads the current
    replay state on the transaction's OWN connection before any application statement,
    again after every commit. A session built inside the current task's exclusive recovery
    scope carries that live lease and is exempt; see ``app/services/erasure/restore.py``.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        from app.services.erasure.restore import bind_recovery_lease

        bind_recovery_lease(self)

    def connection(self, *args: Any, **kwargs: Any) -> Connection:
        # A refused transaction keeps its connection until rollback: never hand it out
        # for a raw ``(await session.connection()).execute(...)``.
        _refused(self)
        return super().connection(*args, **kwargs)

    def close(self) -> None:
        """The log of the family keys a job opened outlives its failure. A request folds that log
        into one row and saves it itself (:func:`request_session`)."""
        from app.audit.log import save_rolled_back_key_unwraps

        try:
            save_rolled_back_key_unwraps(self)
        except Exception as exc:  # noqa: BLE001 - never replaces the job's own error
            logger.error("could not save the key_unwrap log of a job (%s)", type(exc).__name__)
        finally:
            super().close()


_GATE_REFUSED = "restore_gate_refused"


@event.listens_for(RestoreGuardedSession, "after_begin")
def _restore_gate(
    session: Session, transaction: SessionTransaction, connection: Connection
) -> None:
    if transaction.parent is not None:
        return  # A savepoint rides its root transaction's check and shared lock.
    from app.services.erasure.restore import (
        RestoreGateBusyError,
        RestoreReplayPendingError,
        check_serving_gate,
    )

    try:
        check_serving_gate(session, connection)
        from app.security.rls import bind_session_rls_context

        bind_session_rls_context(session, connection)
    except BaseException as exc:
        # The refused transaction stays attached until rollback: keep refusing every
        # further statement, flush and commit on it, never a silent second chance. A
        # failure that is not a refusal (a cancelled or timed-out check, a lost
        # connection) is remembered as busy: the gate was never passed.
        stored = (
            exc
            if isinstance(exc, (RestoreReplayPendingError, RestoreGateBusyError))
            else RestoreGateBusyError()
        )
        session.info[_GATE_REFUSED] = (transaction, stored)
        raise


def _refused(session: Session) -> None:
    refused = session.info.get(_GATE_REFUSED)
    if refused is not None:
        raise refused[1]


@event.listens_for(RestoreGuardedSession, "do_orm_execute")
def _refuse_execute(state: Any) -> None:
    _refused(state.session)


@event.listens_for(RestoreGuardedSession, "before_flush")
def _refuse_flush(session: Session, flush_context: Any, instances: Any) -> None:
    _refused(session)


@event.listens_for(RestoreGuardedSession, "before_commit")
def _refuse_commit(session: Session) -> None:
    _refused(session)


@event.listens_for(RestoreGuardedSession, "after_transaction_end")
def _clear_refusal(session: Session, transaction: SessionTransaction) -> None:
    if transaction.parent is None:
        session.info.pop("rls_allowed_family_ids", None)
        session.info.pop("rls_granted_families", None)
    refused = session.info.get(_GATE_REFUSED)
    if refused is not None and refused[0] is transaction:
        del session.info[_GATE_REFUSED]


def ordinary_session(session: AsyncSession) -> AsyncSession:
    """HTTP sessions are always ordinary: they never inherit a coordinator's exemption."""
    from app.services.erasure.restore import drop_recovery_lease

    drop_recovery_lease(session.sync_session)
    return session


SessionLocal = async_sessionmaker(
    engine,
    expire_on_commit=False,
    class_=AsyncSession,
    sync_session_class=RestoreGuardedSession,
)


_CLEANUP_SECONDS = 10.0


@asynccontextmanager
async def request_session() -> AsyncIterator[AsyncSession]:
    """One request's transactional session.

    Rolls back on ANY exception — note ``except BaseException``, not ``Exception``:
    ``asyncio.CancelledError`` (client disconnect) and timeout errors are
    ``BaseException``s, and missing them is exactly how a cancelled request used to
    orphan an open, lock-holding transaction. We roll back explicitly before re-raising;
    the ``idle_in_transaction_session_timeout`` GUC is the last-resort backstop.

    One ``key_unwrap`` entry counts the family keys the request opened, and it outlives a rollback.
    A request cancelled while its commit is on the way may log that entry twice: nobody knows then
    whether the commit landed, and one entry too many is better than none.
    """
    from app.audit.log import activate_key_unwrap_aggregation

    async with SessionLocal() as session:
        ordinary_session(session)
        activate_key_unwrap_aggregation(session)
        try:
            yield session
            from app.tasks import assert_followups_owned

            assert_followups_owned(session)
            await session.commit()
        except BaseException:
            await _finish_request(session, rollback=True)
            raise
        await _finish_request(session, rollback=False)


@asynccontextmanager
async def side_session(session: AsyncSession) -> AsyncIterator[AsyncSession]:
    """A session of its own on ``session``'s database, for work that must not join its transaction.

    The caller commits. As in :func:`request_session`, the log of the family keys it opened
    outlives a failure or a cancelled request.
    """
    from app.audit.log import activate_key_unwrap_aggregation

    async with AsyncSession(
        bind=session.bind, expire_on_commit=False, sync_session_class=RestoreGuardedSession
    ) as side:
        activate_key_unwrap_aggregation(side)
        try:
            yield side
        finally:
            await _finish_request(side, rollback=True)


async def _finish_request(session: AsyncSession, *, rollback: bool) -> None:
    # Shielded: the middleware's cancelled task group would interrupt every await here.
    with anyio.move_on_after(_CLEANUP_SECONDS, shield=True) as cleanup:
        if rollback:
            await session.rollback()
        await _save_key_use_log(session)
    if cleanup.cancelled_caught:
        logger.error("a request's clean-up ran out of time")


async def _save_key_use_log(session: AsyncSession) -> None:
    """Never replaces the request's own answer: a failure here is only logged."""
    from app.audit.log import save_lost_key_unwraps

    try:
        await save_lost_key_unwraps(session)
    except Exception as exc:  # noqa: BLE001
        logger.error("could not save the key_unwrap log of a request (%s)", type(exc).__name__)
        await session.rollback()


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency that yields the request's session (:func:`request_session`)."""
    async with request_session() as session:
        yield session
