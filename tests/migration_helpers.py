"""Alembic helpers shared by the migration tests and the PostgreSQL race tests.

Kept public because the race tests are orchestration evidence for core services
(tests/crypto_orchestration_cases.py).
"""

from pathlib import Path

from alembic.config import Config

ROOT = Path(__file__).resolve().parents[1]


def _alembic_config(tmp_path, connection):
    (tmp_path / "env.py").write_text(
        "from alembic import context\n"
        "context.configure(connection=context.config.attributes['connection'])\n"
        "with context.begin_transaction():\n"
        "    context.run_migrations()\n"
    )
    config = Config()
    config.set_main_option("script_location", str(tmp_path))
    config.attributes["connection"] = connection
    config.set_main_option("version_locations", str(ROOT / "migrations" / "versions"))
    return config
