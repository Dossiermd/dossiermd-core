"""Migration 0028 refuses to drop the only key of a family the server could open."""

from __future__ import annotations

import importlib
import os
from uuid import uuid4

import pytest
import pytest_asyncio
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

pytestmark = pytest.mark.pg

_migration = importlib.import_module("migrations.versions.0028_drop_server_held_keys")


@pytest_asyncio.fixture
async def connection():
    url = os.environ.get("DM_TEST_DATABASE_URL", "")
    if "postgresql" not in url:
        pytest.skip("no Postgres (DM_TEST_DATABASE_URL)")
    engine = create_async_engine(url)
    schema = "server_held_keys_" + uuid4().hex
    try:
        async with engine.connect() as conn:
            transaction = await conn.begin()
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            await conn.execute(text("CREATE TABLE family_keys (family_id uuid)"))
            await conn.execute(text("CREATE TABLE break_glass_grants (id uuid)"))
            await conn.run_sync(_run, _migration.downgrade)
            yield conn
            await transaction.rollback()
    finally:
        await engine.dispose()


def _run(connection, step) -> None:
    with Operations.context(MigrationContext.configure(connection)):
        step()


async def _columns(connection) -> set[str]:
    rows = await connection.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema()"
        )
    )
    return set(rows.scalars())


async def test_a_family_with_a_server_held_key_stops_the_migration(connection):
    await connection.execute(
        text("INSERT INTO family_keys VALUES (:id, 'wrapped key', 'legacy_kms')"), {"id": uuid4()}
    )
    with pytest.raises(DBAPIError, match="1 families still have a key"):
        async with connection.begin_nested():
            await connection.run_sync(_run, _migration.upgrade)
    assert {"wrapped_dek", "custody_mode", "wrapped_vault_bundle"} <= await _columns(connection)


async def test_the_columns_go_and_a_second_run_changes_nothing(connection):
    await connection.execute(
        text("INSERT INTO family_keys (family_id, custody_mode) VALUES (:id, 'tno_v3')"),
        {"id": uuid4()},
    )
    await connection.run_sync(_run, _migration.upgrade)
    await connection.run_sync(_run, _migration.upgrade)
    assert await _columns(connection) == {"family_id", "id"}
    kept = await connection.scalar(text("SELECT count(*) FROM family_keys"))
    assert kept == 1
