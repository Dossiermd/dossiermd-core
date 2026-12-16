"""Callers keep their durable work on a key-service refusal.

A ``KMSBusy`` is never a failed parse, a provider failure, raw exception text, a success or
a session end: the durable job retries within its existing bound, the ARQ job retries the
same work, and an export job fails with the fixed code the clients turn into safe copy.
"""

from __future__ import annotations

import ast
import datetime
import uuid
from pathlib import Path

import pytest
from arq import Retry

import app.db as _db
from app.models.ai_job import AiJob
from app.security.kms import KMSBusy
from app.services import ai_queue
from tests.test_ai_queue import _register


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


@pytest.mark.asyncio
async def test_a_busy_ai_job_is_requeued_with_the_servers_wait_and_a_fixed_code(
    client, monkeypatch
):
    _, unit_id = await _register(client, "kms-busy-queue@example.com")
    async with _db.SessionLocal() as session:
        await ai_queue.enqueue_ai_job(
            session, family_id=uuid.UUID(unit_id), kind="bogus_kind", payload={}
        )
        await session.commit()

    async def busy(*_args, **_kwargs):
        raise KMSBusy(90)

    monkeypatch.setattr(ai_queue, "run_ai_job", busy)
    before = _now()
    assert await ai_queue.process_next_ai_job(_db.SessionLocal) is True
    async with _db.SessionLocal() as session:
        job = (await session.execute(AiJob.__table__.select())).first()
    assert job.status == ai_queue.STATUS_QUEUED
    assert job.attempts == 1
    assert job.error == "kms_busy"
    scheduled = job.scheduled_at.replace(tzinfo=datetime.UTC)
    # max(server wait 90 s, existing 60 s × attempt): the server's wait wins.
    assert scheduled >= before + datetime.timedelta(seconds=89)

    # The existing MAX_ATTEMPTS bound still ends it — failed with the same fixed code.
    for attempt in range(2, ai_queue.MAX_ATTEMPTS + 1):
        later = _now() + datetime.timedelta(minutes=10 * attempt)
        assert await ai_queue.process_next_ai_job(_db.SessionLocal, now=later) is True
    async with _db.SessionLocal() as session:
        job = (await session.execute(AiJob.__table__.select())).first()
    assert job.status == ai_queue.STATUS_FAILED
    assert job.error == "kms_busy"


@pytest.mark.asyncio
async def test_propagation_retries_the_same_job_after_the_wait(monkeypatch):
    from app.worker import main as worker

    class _Busy:
        async def __aenter__(self):
            raise KMSBusy(45)

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(worker, "SessionLocal", lambda: _Busy())
    with pytest.raises(Retry) as retry:
        await worker.propagate_record_job(
            {"job_try": 1}, str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        )
    assert retry.value.defer_score == 45_000
    with pytest.raises(Retry) as retry:
        await worker.propagate_record_job(
            {"job_try": 2}, str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        )
    assert retry.value.defer_score == 60_000  # the existing backoff when it is longer
    with pytest.raises(KMSBusy):  # the existing five-try bound is unchanged
        await worker.propagate_record_job(
            {"job_try": worker._PROPAGATE_MAX_TRIES},
            str(uuid.uuid4()),
            str(uuid.uuid4()),
            str(uuid.uuid4()),
        )


def _handlers_reraising_kms_busy(path: str, function: str) -> bool:
    tree = ast.parse(Path(path).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef) and node.name == function:
            return "KMSBusy" in ast.unparse(node)
    raise AssertionError(f"{function} not found in {path}")


@pytest.mark.parametrize(
    ("path", "function"),
    [
        ("app/services/documents.py", "parse_document"),  # never a failed parse
        ("app/services/ai_queue.py", "process_next_ai_job"),  # before any conversion
        ("app/services/record_explanations/worker.py", "run_explanation_job"),  # never terminal
        ("app/worker/main.py", "propagate_record_job"),  # arq.Retry, same job
        ("app/services/export_jobs.py", "run_export_job"),  # fixed error code
        ("app/api/auth.py", "_dec_totp"),  # never "incorrect code"
        ("app/cli.py", "main"),  # fixed diagnostic, exit 1
        # The remaining adapters (tests/test_kms_adapters.py pins each behaviour):
        ("app/services/oauth_health.py", "sync_oauth_integration"),  # no "error" status
        ("app/api/integrations.py", "_initial_sync"),  # a committed connect stays a success
        ("app/worker/main.py", "scan_file_job"),  # Retry, never a verdict
        ("app/worker/main.py", "reindex_family_job"),  # Retry within the try bound
        ("app/worker/main.py", "nightly_reindex"),  # closed code, next family
        ("app/worker/main.py", "tick_reminders"),  # isolate the family
        ("app/api/inbound_webhook.py", "postmark_inbound"),  # 503, never 500/accepted
        ("app/api/assistant.py", "chat_stream"),  # 503 before headers; typed late event
    ],
)
def test_every_reviewed_suppression_seam_distinguishes_kms_busy(path, function):
    """Drift guard over the catches the KMS inventory found converting a refusal."""
    if function == "_dec_totp":
        source = Path(path).read_text()
        assert "is_integrity_failure(exc)" in source
        return
    assert _handlers_reraising_kms_busy(path, function)
