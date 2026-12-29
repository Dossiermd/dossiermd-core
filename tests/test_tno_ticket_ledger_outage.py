"""A ticket-ledger (Redis) outage is retryable, not terminal.

Before the fix every ``WorkerTicketError`` — including "redis unavailable" — made a queued AI
job terminal with ``ticket_unusable`` on its first try, and the stored ticket was scrubbed, so
one Redis blip permanently lost every job claimed during it.
"""

from __future__ import annotations

import datetime
import uuid

import pytest

import app.db as _appdb
from app.observability.metrics import METRICS
from app.security.worker_ticket import (
    WorkerTicketError,
    reset_worker_tickets_for_tests,
    worker_vault_ticket,
)
from app.services import ai_queue
from app.services.ai_queue import STATUS_DONE, STATUS_FAILED, STATUS_QUEUED, process_next_ai_job
from tests.test_tno_worker_ticket_sealing import _DownRedis, _job, _MemRedis, _queued_job


def _runner(redis):
    async def run(session, kind, payload, _redis, **_kw):
        async with worker_vault_ticket(
            payload["_worker_ticket"],
            purpose="parse_document",
            family_id=payload_family(payload),
            resource_id=uuid.UUID(str(payload["document_id"])),
            redis=redis,
        ):
            return "parsed"

    return run


def payload_family(payload):
    return uuid.UUID(str(payload["_ticket_family_id"]))


async def test_a_redis_outage_requeues_the_job_with_its_ticket(client, monkeypatch):
    reset_worker_tickets_for_tests()
    job_id, _ = await _queued_job()

    monkeypatch.setattr(ai_queue, "run_ai_job", _runner(_DownRedis()))
    before = dict(METRICS.counters)
    assert await process_next_ai_job(_appdb.SessionLocal, job_id=job_id) is True
    job = await _job(job_id)
    # Before the fix: (failed, "ticket_unusable") and the ticket scrubbed.
    assert job.status == STATUS_QUEUED, job.error
    assert job.error != "ticket_unusable"
    assert "_worker_ticket" in job.payload
    assert METRICS.counters == before

    # Redis is back: the retry opens the same stored ticket and the job completes.
    monkeypatch.setattr(ai_queue, "run_ai_job", _runner(_MemRedis()))
    later = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(hours=1)
    assert await process_next_ai_job(_appdb.SessionLocal, job_id=job_id, now=later) is True
    assert (await _job(job_id)).status == STATUS_DONE


async def test_a_burned_ticket_is_still_terminal(client, monkeypatch):
    reset_worker_tickets_for_tests()
    job_id, _ = await _queued_job()
    redis = _MemRedis()

    async def burned(session, kind, payload, _redis, **_kw):
        async with worker_vault_ticket(
            payload["_worker_ticket"],
            purpose="parse_document",
            family_id=payload_family(payload),
            resource_id=uuid.UUID(str(payload["document_id"])),
            redis=redis,
        ):
            pass
        # A second open of the same ticket after it was burned.
        async with worker_vault_ticket(
            payload["_worker_ticket"],
            purpose="parse_document",
            family_id=payload_family(payload),
            resource_id=uuid.UUID(str(payload["document_id"])),
            redis=redis,
        ):
            return "parsed"

    monkeypatch.setattr(ai_queue, "run_ai_job", burned)
    assert await process_next_ai_job(_appdb.SessionLocal, job_id=job_id) is True
    job = await _job(job_id)
    assert (job.status, job.error) == (STATUS_FAILED, "ticket_unusable")
    assert "_worker_ticket" not in job.payload


class _DownAtBurnRedis(_MemRedis):
    async def set(self, key: str, value: str, **_kw) -> None:
        raise ConnectionError("redis down")


async def test_a_redis_outage_at_the_burn_does_not_run_a_finished_job_again(
    client, monkeypatch, caplog
):
    """The burn follows the work. Its failure used to fail the job, which then ran twice."""
    reset_worker_tickets_for_tests()
    job_id, _ = await _queued_job()
    ticket = (await _job(job_id)).payload["_worker_ticket"]
    redis, runs = _DownAtBurnRedis(), []

    async def run(session, kind, payload, _redis, **_kw):
        async with worker_vault_ticket(
            payload["_worker_ticket"],
            purpose="parse_document",
            family_id=payload_family(payload),
            resource_id=uuid.UUID(str(payload["document_id"])),
            redis=redis,
        ):
            runs.append(payload)
        return "parsed"

    monkeypatch.setattr(ai_queue, "run_ai_job", run)
    with caplog.at_level("WARNING", logger="app.security.worker_ticket"):
        assert await process_next_ai_job(_appdb.SessionLocal, job_id=job_id) is True
    job = await _job(job_id)
    assert job.status == STATUS_DONE, job.error
    assert "_worker_ticket" not in job.payload
    assert "worker ticket not burned after a finished job" in caplog.text
    assert ticket not in caplog.text

    later = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(hours=1)
    await process_next_ai_job(_appdb.SessionLocal, job_id=job_id, now=later)
    assert len(runs) == 1

    # The ticket is still refused for any new use, even though Redis never heard of the burn.
    with pytest.raises(WorkerTicketError, match="already burned"):
        async with worker_vault_ticket(
            ticket,
            purpose="parse_document",
            family_id=payload_family(runs[0]),
            resource_id=uuid.UUID(str(runs[0]["document_id"])),
            redis=redis,
        ):
            raise AssertionError("a burned ticket must not open")
