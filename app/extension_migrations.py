"""Schema migrations for extensions: one Alembic chain per extension, beside the core's.

The core's chain (``migrations/``, version table ``alembic_version``) knows only the core's
tables. An extension that has tables names its own Alembic script directory and version table
in ``Extension.migrations``. ``upgrade_extensions`` brings every loaded extension's chain to
head and is called wherever the core's chain is: API start-up (``DM_AUTO_CREATE_SCHEMA``) and
``python -m app.cli migrate``. Always run the core first: an extension's tables may point at
the core's.

An extension's ``env.py`` is three lines::

    from alembic import context
    from app.extension_migrations import run_env

    run_env(context, version_table="alembic_version_example")
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config

from app.extensions import ExtensionError, Migrations, loaded_extensions

_ROOT = Path(__file__).resolve().parent.parent
_VERSION_TABLE = re.compile(r"alembic_version_[a-z0-9_]{1,40}")


def extension_migrations() -> list[tuple[str, Migrations]]:
    """Each loaded extension's chain, checked: its own version table and a real directory."""
    found: list[tuple[str, Migrations]] = []
    tables: set[str] = set()
    for name, extension in loaded_extensions():
        migrations = extension.migrations
        if migrations is None:
            continue
        table = migrations.version_table
        if _VERSION_TABLE.fullmatch(table) is None or table in tables:
            raise ExtensionError(
                f"extension {name}: the version table must be its own, named "
                f"alembic_version_ followed by a suffix; got {table!r}"
            )
        if not (Path(migrations.script_location) / "env.py").is_file():
            raise ExtensionError(
                f"extension {name}: no Alembic environment at {migrations.script_location}"
            )
        tables.add(table)
        found.append((name, migrations))
    return found


def config_for(migrations: Migrations, *, database_url: str | None = None) -> Config:
    cfg = Config(str(_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", migrations.script_location)
    if database_url is not None:
        cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


def upgrade_extensions(*, database_url: str | None = None) -> list[str]:
    """Bring each loaded extension's chain to head. Returns the names upgraded.

    Synchronous like ``alembic.command``: call it from a thread when a loop is running.
    """
    upgraded = []
    for name, migrations in extension_migrations():
        command.upgrade(config_for(migrations, database_url=database_url), "head")
        upgraded.append(name)
    return upgraded


def run_env(context: Any, *, version_table: str) -> None:
    """The body of an extension's ``env.py``."""
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.config import get_settings
    from app.models import Base

    url = context.config.get_main_option("sqlalchemy.url") or get_settings().database_url
    options = {"target_metadata": Base.metadata, "version_table": version_table}

    if context.is_offline_mode():
        context.configure(url=url, literal_binds=True, **options)
        with context.begin_transaction():
            context.run_migrations()
        return

    def run(connection: Any) -> None:
        context.configure(connection=connection, **options)
        with context.begin_transaction():
            context.run_migrations()

    async def online() -> None:
        connect_args: dict[str, object] = {}
        if url.startswith("postgresql"):
            from app.db import connect_args as app_connect_args

            connect_args = app_connect_args("dm-migrate")
        engine = create_async_engine(url, poolclass=None, connect_args=connect_args)
        async with engine.connect() as connection:
            await connection.run_sync(run)
            await connection.commit()
        await engine.dispose()

    asyncio.run(online())
