"""A lock-wait bound for PostgreSQL tests.

The application's engine sets ``lock_timeout`` (``db_lock_timeout_ms``), which is what turns a
held lock into SQLSTATE 55P03 and so into "busy" or a guard retry. The ``pg_client`` engine sets
none, so a test that contends on a held lock would wait forever. A test that needs the
production behaviour takes its sessions from here.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db import RestoreGuardedSession


@asynccontextmanager
async def bounded_lock_sessions(
    lock_timeout_ms: int = 1500,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        os.environ["DM_TEST_DATABASE_URL"],
        connect_args={"server_settings": {"lock_timeout": str(lock_timeout_ms)}},
    )
    try:
        yield async_sessionmaker(
            engine, expire_on_commit=False, sync_session_class=RestoreGuardedSession
        )
    finally:
        await engine.dispose()
