"""An extension's own Alembic chain runs beside the core's, in its own version table."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app import extension_migrations
from app.extensions import EXTENSION_API_VERSION, Extension, ExtensionError, Migrations

SAMPLE = Path(__file__).resolve().parent / "fixtures/sample_extension/migrations"


def _load(monkeypatch: pytest.MonkeyPatch, *migrations: Migrations | None) -> None:
    loaded = tuple(
        (f"ext{index}", Extension(api_version=EXTENSION_API_VERSION, migrations=entry))
        for index, entry in enumerate(migrations)
    )
    monkeypatch.setattr(extension_migrations, "loaded_extensions", lambda: loaded)


def _tables(path: Path) -> set[str]:
    with sqlite3.connect(path) as connection:
        return {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}


def test_the_chain_creates_its_tables_and_its_own_version_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "db.sqlite"
    url = f"sqlite+aiosqlite:///{database}"
    _load(monkeypatch, None, Migrations(str(SAMPLE), "alembic_version_sample"))
    assert extension_migrations.upgrade_extensions(database_url=url) == ["ext1"]
    assert {"sample_extension_notes", "alembic_version_sample"} <= _tables(database)
    # The core's version table is the core's alone.
    assert "alembic_version" not in _tables(database)
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT version_num FROM alembic_version_sample").fetchall() == [
            ("sample_0001",)
        ]
    # At head already: a second run changes nothing.
    assert extension_migrations.upgrade_extensions(database_url=url) == ["ext1"]


def test_a_baseline_over_existing_tables_only_records_the_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "db.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE sample_extension_notes (id CHAR(32) PRIMARY KEY)")
        connection.execute("INSERT INTO sample_extension_notes VALUES ('kept')")
    _load(monkeypatch, Migrations(str(SAMPLE), "alembic_version_sample"))
    extension_migrations.upgrade_extensions(database_url=f"sqlite+aiosqlite:///{database}")
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT id FROM sample_extension_notes").fetchall() == [("kept",)]


@pytest.mark.parametrize(
    "table", ["alembic_version", "alembic_version_", "versions", "alembic_version_A; DROP"]
)
def test_an_extension_cannot_use_the_core_version_table(
    monkeypatch: pytest.MonkeyPatch, table: str
) -> None:
    _load(monkeypatch, Migrations(str(SAMPLE), table))
    with pytest.raises(ExtensionError, match="version table"):
        extension_migrations.extension_migrations()


def test_two_extensions_cannot_share_a_version_table(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = Migrations(str(SAMPLE), "alembic_version_sample")
    _load(monkeypatch, entry, entry)
    with pytest.raises(ExtensionError, match="version table"):
        extension_migrations.extension_migrations()


def test_a_missing_environment_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _load(monkeypatch, Migrations(str(tmp_path), "alembic_version_sample"))
    with pytest.raises(ExtensionError, match="no Alembic environment"):
        extension_migrations.extension_migrations()
