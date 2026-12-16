"""Refuse to run without an extension whose tables are in the database.

An extension's tables can hold personal data that only the extension knows how to erase and
expire (``app/extensions.py``: the erasure participant and the retention rules). If the server
starts without it, erasure and retention would skip that data and report success.

So each start-up records, in ``instance_settings``, which tables every loaded extension owns.
When a recorded extension is no longer loaded and one of its tables still exists, the API, the
worker and the erasure and restore commands refuse to start in production and staging, and warn
elsewhere. The way out is to load the extension again, or to drop its tables deliberately.
"""

from __future__ import annotations

import logging

from sqlalchemy import Connection, MetaData, inspect
from sqlalchemy.exc import SQLAlchemyError

import app.db as _db
from app.extensions import loaded_extensions
from app.models.base import Base
from app.models.instance_setting import InstanceSetting

logger = logging.getLogger(__name__)

SETTING_KEY = "extension_tables_v1"


class ExtensionMissingError(RuntimeError):
    """The database holds tables of an extension that is not loaded."""


class PurgeRefusedError(RuntimeError):
    """The purge would remove tables that are in use, or there is nothing recorded to remove."""


def extension_tables() -> dict[str, list[str]]:
    """The tables each loaded extension owns: those mapped in its ``model_modules``."""
    owned: dict[str, list[str]] = {}
    for name, extension in loaded_extensions():
        modules = set(extension.model_modules)
        owned[name] = sorted(
            {
                mapper.local_table.name  # type: ignore[attr-defined]
                for mapper in Base.registry.mappers
                if mapper.class_.__module__ in modules
            }
        )
    return owned


def orphaned(
    recorded: dict[str, list[str]], loaded: set[str], existing: set[str]
) -> dict[str, list[str]]:
    """Recorded extensions that are not loaded, with their tables that still exist."""
    return {
        name: present
        for name, tables in sorted(recorded.items())
        if name not in loaded and (present := sorted(set(tables) & existing))
    }


async def startup_guard(*, production: bool) -> None:
    loaded = extension_tables()
    try:
        async with _db.SessionLocal() as session:
            row = await session.get(InstanceSetting, SETTING_KEY)
            recorded: dict[str, list[str]] = dict(row.value) if row is not None else {}
            # A loaded extension's entry is replaced; an absent one's is kept as the record.
            merged = {**recorded, **{name: tables for name, tables in loaded.items() if tables}}
            if merged != recorded:
                if row is None:
                    session.add(InstanceSetting(key=SETTING_KEY, value=merged))
                else:
                    row.value = merged
                await session.commit()
            missing = {name: tables for name, tables in recorded.items() if name not in loaded}
            if not missing:
                return
            connection = await session.connection()
            existing = set(await connection.run_sync(lambda sync: inspect(sync).get_table_names()))
    except (SQLAlchemyError, OSError) as exc:
        # No settings table yet (migrations not applied) or no database: other start-up
        # checks own those cases, and with no tables there is nothing to protect.
        logger.debug("extension guard skipped: %s", type(exc).__name__)
        return
    problems = orphaned(missing, set(loaded), existing)
    if not problems:
        return
    detail = "; ".join(f"{name} ({', '.join(tables)})" for name, tables in problems.items())
    message = (
        "The database holds tables of an extension that is not loaded: "
        f"{detail}. Erasure and retention would skip them. Name the extension in "
        "DM_EXTENSIONS, or remove its tables deliberately."
    )
    if production:
        raise ExtensionMissingError(message)
    logger.warning(message)


def purge_phrase(name: str) -> str:
    """What the operator types to confirm the purge of one extension."""
    return f"purge {name}"


async def purge(name: str, *, confirmation: str, actor_id: str) -> list[str]:
    """Drop the recorded tables of an extension that is no longer loaded. Returns those dropped.

    For an instance that once ran the extension and will not again. The data is gone for
    good: nothing here exports or erases it first. One audit row records the count.
    """
    from app.audit.log import AuditDetails, record_audit
    from app.models.audit import ActorType, AuditAction

    if confirmation != purge_phrase(name):
        raise PurgeRefusedError(f"Type exactly: {purge_phrase(name)}")
    if name in {loaded for loaded, _ in loaded_extensions()}:
        raise PurgeRefusedError(
            f"{name} is loaded. Remove it from DM_EXTENSIONS first: its tables are in use."
        )
    async with _db.SessionLocal() as session:
        row = await session.get(InstanceSetting, SETTING_KEY)
        recorded: dict[str, list[str]] = dict(row.value) if row is not None else {}
        if row is None or name not in recorded:
            raise PurgeRefusedError(f"No tables are recorded for an extension named {name}.")
        core = set(Base.metadata.tables)
        wanted = [table for table in recorded[name] if table not in core]
        connection = await session.connection()

        def drop(sync_connection: Connection) -> list[str]:
            existing = set(inspect(sync_connection).get_table_names())
            present = [table for table in wanted if table in existing]
            reflected = MetaData()
            reflected.reflect(bind=sync_connection, only=present)
            reflected.drop_all(
                bind=sync_connection, tables=[reflected.tables[table] for table in present]
            )
            return sorted(present)

        dropped = await connection.run_sync(drop)
        row.value = {key: value for key, value in recorded.items() if key != name}
        await record_audit(
            session,
            actor_type=ActorType.admin,
            actor_id=actor_id,
            action=AuditAction.extension_purge,
            details=AuditDetails(count=len(dropped)),
        )
        await session.commit()
    logger.warning("purged extension %s: dropped %d table(s)", name, len(dropped))
    return dropped
