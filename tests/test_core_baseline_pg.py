"""``python -m app.cli migrate`` builds an empty database, on the separate migration database.

The core chain starts at one baseline (``0001_core_baseline``), so this is the strict lane's
migration proof: from an empty schema the command reaches every head (the core's and each loaded
extension's), creates every model table and column, and a second run changes nothing. Every node
is in ``tests/pg_races.py`` REQUIRED_MIGRATION_NODES, so the strict lane refuses a skip:

    DM_TEST_MIGRATION_DATABASE_URL=... python -m pytest -p no:cacheprovider -W ignore \
      tests/test_core_baseline_pg.py
"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.extension_migrations import config_for, extension_migrations
from app.models import Base
from tests.pg_races import current_heads, probe_migration_store, validate_migration_url

pytestmark = [pytest.mark.pg, pytest.mark.security_foundation]
ROOT = Path(__file__).resolve().parents[1]


def _migration_url():
    value = os.environ.get("DM_TEST_MIGRATION_DATABASE_URL")
    if value is None:
        # The strict lane refuses this skip (REQUIRED_MIGRATION_NODES).
        pytest.skip("Set separate disposable DM_TEST_MIGRATION_DATABASE_URL for migration proof")
    url = validate_migration_url(value)
    try:
        asyncio.run(probe_migration_store(url))
    except Exception:
        pytest.fail(
            "Separate migration PostgreSQL database is unavailable or not distinct", pytrace=False
        )
    return url


async def _execute(url, *statements):
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            results = [await connection.execute(text(sql)) for sql in statements]
            return [result.all() if result.returns_rows else None for result in results]
    finally:
        await engine.dispose()


def _migrate(url):
    subprocess.run(  # noqa: S603 -- fixed interpreter and module
        [sys.executable, "-m", "app.cli", "migrate"],
        cwd=ROOT,
        env={
            **os.environ,
            "DM_DATABASE_URL": url.render_as_string(hide_password=False),
            "PYTHONPATH": os.pathsep.join([str(ROOT), os.environ.get("PYTHONPATH", "")]),
        },
        check=True,
        capture_output=True,
        timeout=600,
    )


def _version_tables():
    # Validated names (app/extension_migrations.py): alembic_version_ and a lowercase suffix.
    return ["alembic_version", *(m.version_table for _, m in extension_migrations())]


def _state(url):
    tables = _version_tables()
    *versions, columns = asyncio.run(
        _execute(
            url,
            *(f"SELECT version_num FROM {table}" for table in tables),  # noqa: S608
            "SELECT table_name, column_name FROM information_schema.columns"
            " WHERE table_schema = 'public'",
        )
    )
    return (
        {table: {row[0] for row in rows} for table, rows in zip(tables, versions, strict=True)},
        {(table, column) for table, column in columns},
    )


def test_migrate_builds_an_empty_database_to_every_head():
    url = _migration_url()
    asyncio.run(_execute(url, "DROP SCHEMA IF EXISTS public CASCADE", "CREATE SCHEMA public"))

    _migrate(url)
    versions, columns = _state(url)

    heads = {"alembic_version": current_heads()}
    for _, migrations in extension_migrations():
        script = ScriptDirectory.from_config(config_for(migrations))
        heads[migrations.version_table] = set(script.get_heads())
    assert versions == heads
    missing = {
        (table.name, column.name)
        for table in Base.metadata.sorted_tables
        for column in table.columns
    } - columns
    assert not missing, sorted(missing)

    _migrate(url)
    assert _state(url) == (versions, columns)
