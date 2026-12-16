"""Actual assistant expansion and durable repair races on PostgreSQL."""

from __future__ import annotations

import uuid
from contextvars import ContextVar

import pytest
import pytest_asyncio
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import db
from app.models import Base
from app.models.instance_setting import InstanceSetting
from app.services import authority_repair as repair
from tests.migration_helpers import _alembic_config
from tests.pg_races import PgRaceHarness
from tests.test_assistant_provenance_repair import (
    KEY,
    PENDING,
    _assert_schema,
)

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.asyncio]
runner = ContextVar("assistant_repair_runner", default=False)


@pytest_asyncio.fixture
async def assistant_store(pg_race, monkeypatch):
    schema = "assistant_repair_" + uuid.uuid4().hex
    async with pg_race.engine.begin() as connection:
        await connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        pg_race.engine.url, connect_args={"server_settings": {"search_path": schema}}
    )
    async with engine.begin() as connection:

        def create(sync):
            Base.metadata.create_all(
                sync,
                tables=[
                    Base.metadata.tables[n]
                    for n in (
                        "users",
                        "families",
                        "family_members",
                        "instance_settings",
                        "assistant_threads",
                        "assistant_messages",
                        "assistant_thread_subjects",
                        "assistant_thread_sources",
                    )
                ],
            )
            # Every repair starts complete, as on a database the baseline built.
            for key in (KEY, repair.ACTOR_REPAIR_KEY, repair.BRIDGE_REPAIR_KEY):
                sync.execute(
                    InstanceSetting.__table__.insert().values(
                        key=key, value={**PENDING, "state": "complete", "stage": "complete"}
                    )
                )

        await connection.run_sync(create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db, "SessionLocal", factory)
    try:
        yield factory, PgRaceHarness(engine, watchdog_seconds=10)
    finally:
        await engine.dispose()
        async with pg_race.engine.begin() as connection:
            await connection.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))


async def test_assistant_fresh_postgres_full_chain_starts_complete(pg_race, tmp_path):
    # A schema-only search_path hides installed extension operators; adding public
    # would instead adopt the race database's existing Alembic marker. Use an empty DB.
    name = "assistant_fresh_" + uuid.uuid4().hex
    admin = create_async_engine(
        pg_race.engine.url, isolation_level="AUTOCOMMIT", connect_args=db.connect_args()
    )
    try:
        async with admin.connect() as connection:
            await connection.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE template0')
        fresh = create_async_engine(
            pg_race.engine.url.set(database=name), connect_args=db.connect_args()
        )
        try:
            async with fresh.connect() as connection:

                def upgrade(sync):
                    assert sync.scalar(sa.text("SELECT current_database()")) == name
                    assert sa.inspect(sync).get_table_names(schema="public") == []
                    sync.commit()  # Alembic must own autocommit-capable DDL transactions.
                    config = _alembic_config(tmp_path, sync)
                    command.upgrade(config, "head")
                    command.upgrade(config, "head")
                    _assert_schema(sync)
                    assert (
                        sync.scalar(sa.text("SELECT version_num FROM public.alembic_version"))
                        == ScriptDirectory.from_config(config).get_current_head()
                    )
                    assert sync.scalar(
                        sa.text("SELECT value FROM public.instance_settings WHERE key=:key"),
                        {"key": KEY},
                    ) == {**PENDING, "state": "complete", "stage": "complete"}

                await connection.run_sync(upgrade)
        finally:
            await fresh.dispose()
            async with admin.connect() as connection:
                await connection.exec_driver_sql(f'DROP DATABASE "{name}"')
    finally:
        await admin.dispose()
