"""Which build this process runs: the image's commit and the migrations it ships."""

from __future__ import annotations

import logging
import os
from pathlib import Path

_MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


def build_revision() -> str:
    """The commit the image was built from, or ``unknown`` when the build did not name one."""
    return os.environ.get("DOSSIERMD_BUILD") or "unknown"


def log_build(process: str) -> None:
    """One line at start-up, so an old image that was never rebuilt shows in the log."""
    from alembic.script import ScriptDirectory

    head = ScriptDirectory(str(_MIGRATIONS)).get_current_head()
    # Its own handler: uvicorn leaves the root logger bare, which drops INFO lines.
    logger = logging.getLogger("dossiermd.build")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler()
    # The services' normal line, which scripts/check_service_logs.py accepts.
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.handlers = [handler]
    logger.info("starting process=%s build=%s migration_head=%s", process, build_revision(), head)
