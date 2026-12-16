"""Test-only child process for the restore/replay SIGKILL/restart proof (tests/test_restore_replay_pg.py).

``python -m tests.restore_replay_process restore <config.json>`` restores one backup through the
real recovery scope + v1/v2 restore core, commits rows + the pending marker, prints only the
fixed line ``rows_committed`` and then blocks on stdin until the parent kills it.
``python -m tests.restore_replay_process resume <config.json>`` runs the real coordinator
(``resume_restore_replays``, the worker-startup path) and prints ``completed <n>``.

No DSN, phrase or PHI is printed or passed in argv: the database comes from the disposable
``DM_TEST_DATABASE_URL`` environment, the phrase from a 0600 file named in the config. Never
shipped as a production crash hook.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path


async def _setup(config: dict) -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import app.db as app_db
    from app.backup import runner
    from app.config import get_settings
    from tests.restore_helpers import HostRestoreRunner

    get_settings().erasure_ledger_dir = config["ledger_dir"]
    engine = create_async_engine(os.environ["DM_TEST_DATABASE_URL"], pool_size=2, max_overflow=0)
    app_db.SessionLocal = async_sessionmaker(
        engine, expire_on_commit=False, sync_session_class=app_db.RestoreGuardedSession
    )
    spool = Path(config["spool_dir"])
    runner.OperatorRestoreRunner = lambda **kwargs: HostRestoreRunner(directory=spool, **kwargs)


async def _restore(config: dict) -> None:
    import app.db as app_db
    from app.backup.archive import restore_backup, restore_backup_archive
    from app.security.principal import Principal
    from app.services.erasure.restore import recovery_scope

    phrase = Path(config["phrase_path"]).read_text().strip()
    data = Path(config["backup_path"]).read_bytes()
    async with recovery_scope():
        async with app_db.SessionLocal() as session:
            if config["format"] == "v1":
                await restore_backup(
                    session, json.loads(data), phrase, Principal.worker("restore-proof")
                )
            else:
                await restore_backup_archive(
                    session, data, phrase, Principal.worker("restore-proof")
                )
            await session.commit()  # Rows + pending marker become visible together.
        print("rows_committed", flush=True)
        sys.stdin.readline()  # Parked before replay; the parent SIGKILLs us here.


async def _resume(config: dict) -> None:
    from app.services.erasure.restore import resume_restore_replays

    print(f"completed {await resume_restore_replays()}", flush=True)


async def main(mode: str, config_path: str) -> None:
    config = json.loads(Path(config_path).read_text())
    await _setup(config)
    await (_restore if mode == "restore" else _resume)(config)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
