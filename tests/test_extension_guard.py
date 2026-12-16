"""The start-up guard: an extension's tables must not outlive the extension unnoticed."""

from __future__ import annotations

import logging

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db as db
from app.models.instance_setting import InstanceSetting
from app.services import extension_guard
from app.services.extension_guard import (
    SETTING_KEY,
    ExtensionMissingError,
    orphaned,
    startup_guard,
)


def test_orphaned_names_only_unloaded_extensions_whose_tables_exist() -> None:
    recorded = {"gone": ["b", "a", "dropped"], "loaded": ["c"], "clean": ["dropped"]}
    assert orphaned(recorded, {"loaded"}, {"a", "b", "c"}) == {"gone": ["a", "b"]}


@pytest.fixture
async def database(monkeypatch: pytest.MonkeyPatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(InstanceSetting.__table__.create)
        await connection.exec_driver_sql("CREATE TABLE widgets (id INTEGER PRIMARY KEY)")
    monkeypatch.setattr(db, "SessionLocal", async_sessionmaker(engine, expire_on_commit=False))
    yield engine
    await engine.dispose()


def _loaded(monkeypatch: pytest.MonkeyPatch, tables: dict[str, list[str]]) -> None:
    monkeypatch.setattr(extension_guard, "extension_tables", lambda: tables)


async def _recorded() -> dict[str, list[str]] | None:
    async with db.SessionLocal() as session:
        row = await session.get(InstanceSetting, SETTING_KEY)
        return None if row is None else dict(row.value)


async def test_a_loaded_extension_has_its_tables_recorded(
    database: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    _loaded(monkeypatch, {"sample": ["widgets"]})
    await startup_guard(production=True)
    assert await _recorded() == {"sample": ["widgets"]}


async def test_production_refuses_when_a_recorded_extension_is_not_loaded(
    database: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    _loaded(monkeypatch, {"sample": ["widgets"]})
    await startup_guard(production=True)
    _loaded(monkeypatch, {})
    with pytest.raises(ExtensionMissingError, match=r"sample \(widgets\)"):
        await startup_guard(production=True)
    # The record survives the refusal, so the next start refuses too.
    assert await _recorded() == {"sample": ["widgets"]}


async def test_development_warns_instead_of_refusing(
    database: object, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _loaded(monkeypatch, {"sample": ["widgets"]})
    await startup_guard(production=False)
    _loaded(monkeypatch, {})
    with caplog.at_level(logging.WARNING, logger=extension_guard.__name__):
        await startup_guard(production=False)
    assert "sample (widgets)" in caplog.text


async def test_dropping_the_tables_is_the_deliberate_way_out(
    database, monkeypatch: pytest.MonkeyPatch
) -> None:
    _loaded(monkeypatch, {"sample": ["widgets"]})
    await startup_guard(production=True)
    async with database.begin() as connection:
        await connection.exec_driver_sql("DROP TABLE widgets")
    _loaded(monkeypatch, {})
    await startup_guard(production=True)


async def test_a_database_without_the_settings_table_is_left_to_other_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(db, "SessionLocal", async_sessionmaker(engine))
    _loaded(monkeypatch, {"sample": ["widgets"]})
    await startup_guard(production=True)
    await engine.dispose()


async def _purge_setup(monkeypatch: pytest.MonkeyPatch, engine) -> None:
    from app.models.audit import AuditLog

    async with engine.begin() as connection:
        await connection.run_sync(AuditLog.__table__.create)
        await connection.exec_driver_sql(
            "CREATE TABLE widget_parts (id INTEGER PRIMARY KEY, "
            "widget_id INTEGER REFERENCES widgets (id))"
        )
    _loaded(monkeypatch, {"sample": ["widgets", "widget_parts", "users"]})
    await startup_guard(production=True)
    _loaded(monkeypatch, {})


async def test_purge_drops_the_recorded_tables_and_writes_an_audit_row(
    database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import inspect, select

    from app.models.audit import AuditAction, AuditLog

    await _purge_setup(monkeypatch, database)
    # "users" is a core table a hostile or mistaken record names: it is never dropped.
    dropped = await extension_guard.purge("sample", confirmation="purge sample", actor_id="cli")
    assert dropped == ["widget_parts", "widgets"]
    async with database.connect() as connection:
        remaining = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
    assert "widgets" not in remaining and "widget_parts" not in remaining
    assert await _recorded() == {}
    async with db.SessionLocal() as session:
        row = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.extension_purge)
            )
        ).scalar_one()
    assert row.actor_id == "cli"
    assert row.reason == "removed 2 extension tables"
    # With the tables and the record gone, production starts again.
    await startup_guard(production=True)


@pytest.mark.parametrize("typed", ["", "sample", "purge  sample", "PURGE sample", "yes"])
async def test_purge_needs_the_exact_phrase(
    database, monkeypatch: pytest.MonkeyPatch, typed: str
) -> None:
    await _purge_setup(monkeypatch, database)
    with pytest.raises(extension_guard.PurgeRefusedError, match="Type exactly: purge sample"):
        await extension_guard.purge("sample", confirmation=typed, actor_id="cli")
    assert await _recorded() == {"sample": ["widgets", "widget_parts", "users"]}


async def test_purge_refuses_a_loaded_extension(database, monkeypatch: pytest.MonkeyPatch) -> None:
    await _purge_setup(monkeypatch, database)
    monkeypatch.setattr(extension_guard, "loaded_extensions", lambda: (("sample", object()),))
    with pytest.raises(extension_guard.PurgeRefusedError, match="is loaded"):
        await extension_guard.purge("sample", confirmation="purge sample", actor_id="cli")


async def test_purge_refuses_a_name_with_no_record(
    database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _purge_setup(monkeypatch, database)
    with pytest.raises(extension_guard.PurgeRefusedError, match="No tables are recorded"):
        await extension_guard.purge("other", confirmation="purge other", actor_id="cli")


# --- Every entry point runs the guard ----------------------------------------------
#
# The guard itself is tested above. Here each entry point the security review names is run
# with a guard that refuses, as the real one does in production with an extension's tables
# present and the extension absent: the entry point must stop, and must ask with the
# deployment's own production flag.


class _Refused(ExtensionMissingError):
    pass


@pytest.fixture
def refusing_guard(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    asked: list[bool] = []

    async def refuse(*, production: bool) -> None:
        asked.append(production)
        raise _Refused("extension tables without their extension")

    monkeypatch.setattr(extension_guard, "startup_guard", refuse)
    return asked


@pytest.fixture
def production(monkeypatch: pytest.MonkeyPatch):
    from app.config import get_settings

    settings = get_settings().model_copy(update={"environment": "production"})
    assert settings.is_production
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    return settings


async def test_the_api_refuses_to_start(
    refusing_guard: list[bool], production, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi import FastAPI

    from app import main

    settings = production.model_copy(update={"auto_create_schema": False})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(settings.__class__, "validate_for_production", lambda self: None)
    monkeypatch.setattr(settings.__class__, "validate_kms_probe_settings", lambda self: None)
    monkeypatch.setattr(main, "_verify_master_key_loadable", lambda settings: None)
    monkeypatch.setattr("app.process_guard.assert_parent_protected", lambda: None)
    monkeypatch.setattr(main.exec_guard, "install", lambda name: None)
    monkeypatch.setattr("app.services.authority_repair.startup_guard", AsyncMock())
    monkeypatch.setattr("app.services.sessions.startup_guard", AsyncMock())
    monkeypatch.setattr("app.services.erasure.ledger.startup_guard", AsyncMock())
    monkeypatch.setattr(main, "engine", SimpleNamespace(dispose=AsyncMock()))
    with pytest.raises(_Refused):
        async with main.lifespan(FastAPI()):
            pytest.fail("the API served with an extension's tables and no extension")
    assert refusing_guard == [True]


async def test_the_worker_refuses_to_start(
    refusing_guard: list[bool], production, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    from app.worker import main as worker

    monkeypatch.setattr(worker, "get_settings", lambda: production)
    monkeypatch.setattr(production.__class__, "validate_for_production", lambda self: None)
    monkeypatch.setattr("app.process_guard.assert_parent_protected", lambda: None)
    monkeypatch.setattr(worker.exec_guard, "install", lambda name: None)
    monkeypatch.setattr(worker, "install_private_logging", lambda: None)

    @asynccontextmanager
    async def no_session():
        yield None

    monkeypatch.setattr("app.db.SessionLocal", no_session)
    monkeypatch.setattr("app.services.erasure.restore.assert_restore_ready", AsyncMock())
    monkeypatch.setattr(
        "app.services.authority_repair.assert_authority_repairs_complete", AsyncMock()
    )
    verdict = AsyncMock()
    monkeypatch.setattr("app.services.erasure.ledger.startup_ledger_verdict", verdict)
    with pytest.raises(_Refused):
        await worker.on_startup({"redis": AsyncMock()})
    assert refusing_guard == [True]
    verdict.assert_not_awaited()


async def test_the_retention_cron_refuses_to_sweep(
    refusing_guard: list[bool], production, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from app.worker import main as worker

    monkeypatch.setattr(worker, "get_settings", lambda: production)
    sweep = AsyncMock()
    monkeypatch.setattr(worker, "run_retention_sweep", sweep)
    with pytest.raises(_Refused):
        await worker.retention_sweep({})
    assert refusing_guard == [True]
    sweep.assert_not_awaited()


@pytest.mark.parametrize("command", ["_erase", "_erase_closed_accounts", "_reapply_erasures"])
async def test_the_erasure_commands_refuse_to_run(
    refusing_guard: list[bool], production, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from app import cli

    @asynccontextmanager
    async def no_scope():
        yield

    monkeypatch.setattr("app.services.erasure.restore.recovery_scope", no_scope)

    async def replay(**_: object) -> None:
        pytest.fail("erasures replayed with an extension's tables and no extension")

    monkeypatch.setattr(cli, "_replay_erasures", replay)
    with pytest.raises(_Refused):
        await getattr(cli, command)(SimpleNamespace(restored_database=False))
    assert refusing_guard == [True]


async def test_restore_refuses_to_run(
    refusing_guard: list[bool], production, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from app import cli

    @asynccontextmanager
    async def nothing():
        yield SimpleNamespace(backup=SimpleNamespace(tno_key_metadata=None), blobs=None)

    async def prepare(fh: object):
        return nothing()

    monkeypatch.setattr("app.security.recovery.is_valid_recovery_code", lambda code: True)
    monkeypatch.setattr("app.backup.runner.prepare_backup_restore", prepare)
    monkeypatch.setattr("app.services.erasure.restore.recovery_scope", nothing)

    async def restored(*_: object) -> None:
        pytest.fail("restored with an extension's tables and no extension")

    monkeypatch.setattr("app.backup.archive._restore_validated", restored)
    archive = tmp_path / "b.zip"
    archive.write_bytes(b"")
    args = SimpleNamespace(recovery_code="x", **{"in": str(archive)})
    with pytest.raises(_Refused):
        await cli._restore(args)
    assert refusing_guard == [True]


def test_every_entry_point_that_touches_erasure_or_restore_runs_the_guard() -> None:
    """The API, the worker and the CLI commands that erase or restore call the guard."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    cli = ast.parse((root / "app/cli.py").read_text())
    calls_guard = {
        node.name
        for node in ast.walk(cli)
        if isinstance(node, ast.AsyncFunctionDef)
        and any(
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and call.func.id == "_extension_guard"
            for call in ast.walk(node)
        )
    }
    assert {"_restore", "_reapply_erasures", "_erase", "_erase_closed_accounts"} <= calls_guard
    for path in ("app/main.py", "app/worker/main.py"):
        source = (root / path).read_text()
        assert "from app.services.extension_guard import startup_guard" in source, path
        assert "await extension_startup_guard(production=" in source, path
