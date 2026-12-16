"""A server that has never imported ICD-10-CM queues the one-click import itself.

The 2026-10-13 prod deploy created a fresh database and nobody clicked Import on the
operator console's Data sources card, so the condition picker offered only the curated
concepts — the full code set is searched from `medical_codes`, which only an import fills.
The worker now queues that import on startup, and from the daily catalog check in case
startup raced the migrations. Once only: every import path writes the `icd10` status row
first, so any row means it was already tried (an offline server keeps its one error)."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import get_settings
from app.models.medical_code import CodeSourceStatus


@pytest.fixture
def worker(client, monkeypatch):
    import app.db as _appdb
    from app.worker import main

    monkeypatch.setattr(main, "SessionLocal", _appdb.SessionLocal)
    # The release check itself is covered in test_catalog_releases.py; here it only has to
    # stay out of the way of the first-import backstop that rides its cron.
    monkeypatch.setattr(main, "check_catalog_releases", AsyncMock())
    return main


def _redis() -> SimpleNamespace:
    return SimpleNamespace(enqueue_job=AsyncMock())


def _code_imports(redis: SimpleNamespace) -> list:
    return [c for c in redis.enqueue_job.await_args_list if c.args[:1] == ("bulk_code_import_job",)]


async def test_startup_queues_the_icd10_import_when_it_was_never_imported(worker):
    redis = _redis()
    await worker.on_startup({"redis": redis})
    [call] = _code_imports(redis)
    # An empty ref is the configured DM_ICD10_CODES_URL, as on the admin card's Import.
    assert call.args == ("bulk_code_import_job", "icd10", "")
    # A fixed job id, so two workers starting together queue it once.
    assert call.kwargs == {"_job_id": "icd10-first-import"}


async def test_the_daily_catalog_check_queues_it_when_startup_missed_it(worker):
    redis = _redis()
    await worker.catalog_release_check({"redis": redis})
    [call] = _code_imports(redis)
    assert call.args == ("bulk_code_import_job", "icd10", "")


@pytest.mark.parametrize("status", ["idle", "running", "ok", "error"])
async def test_any_icd10_status_row_means_it_was_already_tried(worker, status):
    import app.db as _appdb

    async with _appdb.SessionLocal() as session:
        session.add(CodeSourceStatus(source="icd10", status=status))
        await session.commit()
    redis = _redis()
    await worker.on_startup({"redis": redis})
    await worker.catalog_release_check({"redis": redis})
    assert _code_imports(redis) == []


async def test_a_blank_codes_url_turns_it_off(worker, monkeypatch):
    monkeypatch.setattr(get_settings(), "icd10_codes_url", "", raising=False)
    redis = _redis()
    await worker.on_startup({"redis": redis})
    await worker.catalog_release_check({"redis": redis})
    assert _code_imports(redis) == []


async def test_a_failed_check_never_stops_the_worker_booting(worker, monkeypatch, caplog):
    # e.g. on a brand-new compose install the API may still be running the migrations.
    monkeypatch.setattr(
        worker, "enqueue_icd10_first_import", AsyncMock(side_effect=RuntimeError("no table"))
    )
    with caplog.at_level(logging.WARNING, logger="mm.worker"):
        await worker.on_startup({"redis": _redis()})
    assert "ICD-10" in caplog.text and "RuntimeError" in caplog.text
