"""Shared secops test helpers."""

from __future__ import annotations

import asyncio
import os
import secrets
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import asyncpg
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.secops import SecopsAlert, SecopsEvent
from app.services.secops import pseudonym
from app.services.secops.engine import TickResult, run_tick
from app.services.secops.flusher import flush_now
from app.services.secops.signals import SignalKind


def pg_url() -> str:
    return os.environ.get("DM_TEST_DATABASE_URL") or os.environ.get("DM_DATABASE_URL", "")


def pg_dsn() -> str:
    return pg_url().replace("postgresql+asyncpg://", "postgresql://", 1)


async def tick_now(now: datetime | None = None) -> TickResult:
    """Flushes, then ticks a minute on, so the window lag includes what was just emitted."""
    await flush_now()
    return await run_tick(now=(now or datetime.now(UTC)) + timedelta(seconds=60))


async def _discard(_chunk: bytes) -> None:
    return None


@asynccontextmanager
async def hold_copy(*, application_name: str) -> AsyncIterator[None]:
    """A `COPY TO` open for the whole block: `pg_stat_progress_copy` lists only running copies."""
    copier = await asyncpg.connect(pg_dsn(), server_settings={"application_name": application_name})
    watcher = await asyncpg.connect(pg_dsn())
    pid = copier.get_server_pid()
    task = asyncio.create_task(
        copier.copy_from_query("SELECT pg_sleep(0.5) FROM generate_series(1, 20)", output=_discard)
    )
    try:
        for _ in range(100):
            if await watcher.fetchval(
                "SELECT count(*) FROM pg_stat_progress_copy WHERE pid = $1", pid
            ):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("the copy never started")
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        copier.terminate()
        # The server only notices a gone client when it next writes, so a later test would
        # count this copy too.
        await watcher.fetchval("SELECT pg_terminate_backend($1)", pid)
        while await watcher.fetchval("SELECT count(*) FROM pg_stat_activity WHERE pid = $1", pid):
            await asyncio.sleep(0.05)
        await watcher.close()


async def flusher_alive(
    session: AsyncSession, now: datetime, roles: Iterable[str] = ("api", "worker")
) -> None:
    """The rows a running flusher loop leaves, for a test that holds `collector` and `http` live."""
    for role in roles:
        session.add(
            SecopsEvent(
                bucket=now.replace(minute=0, second=0, microsecond=0),
                dedupe_key=secrets.token_bytes(32),
                kind=SignalKind.SENSOR_FLUSHER_ALIVE.value,
                category="platform",
                attrs={"role": role},
                count=1,
                first_seen_at=now.replace(microsecond=0),
                last_seen_at=now,
                key_id=pseudonym.key_id(),
            )
        )
    await session.flush()


async def events(session: AsyncSession, kind: str | SignalKind | None = None) -> list[SecopsEvent]:
    query = select(SecopsEvent).order_by(SecopsEvent.first_seen_at, SecopsEvent.dedupe_key)
    if kind is not None:
        # A plain string too: `audit.*` rows are stored kinds outside the enum.
        query = query.where(SecopsEvent.kind == getattr(kind, "value", kind))
    return list((await session.scalars(query)).all())


async def alerts(session: AsyncSession, rule_id: str | None = None) -> list[SecopsAlert]:
    query = select(SecopsAlert).order_by(SecopsAlert.first_seen_at, SecopsAlert.id)
    if rule_id is not None:
        query = query.where(SecopsAlert.rule_id == rule_id)
    return list((await session.scalars(query)).all())
