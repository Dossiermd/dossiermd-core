"""Durable AI-job queue (app/services/ai_queue.py).

The queue is the ``ai_jobs`` table — ARQ is only a wake-up — so everything here
drives the service directly over the test schema: plan-based priority stamping,
claim order, retry/backoff to failure, stale-running requeue, and the dispatcher's
durable-row insert + inline fallback when the wake-up can't be enqueued.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select

import app.db as _db
from app.models.ai_job import AiJob
from app.models.document import Document, ParseStatus
from app.models.family import Family
from app.services import ai_queue
from app.tasks import ArqDispatcher
from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


async def _register(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, unit_id


async def _upload_txt(client, token: str, unit_id: str) -> str:
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    resp = await client.post(
        f"/families/{unit_id}/documents",
        files={"file": ("readings.txt", b"Weight: 82 kg\nPulse: 64 bpm\n", "text/plain")},
        data={"member_id": self_id, "document_type": "other"},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()[0]["id"]


# --- Priority stamping ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_priority_is_top_without_billing(db_session):
    """Billing off (and always on the core alone): every job enqueues at the top priority.
    The plan-based priorities are tested with the hosted extension."""
    fam = Family(name="Prio")
    db_session.add(fam)
    await db_session.flush()
    assert await ai_queue.ai_job_priority(db_session, fam.id) == ai_queue.PRIORITY_PREMIUM
    job = await ai_queue.enqueue_ai_job(
        db_session,
        family_id=fam.id,
        kind=ai_queue.KIND_PARSE_DOCUMENT,
        payload={"document_id": str(uuid.uuid4())},
    )
    assert job.priority == ai_queue.PRIORITY_PREMIUM


# --- Claim order ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_claim_order_premium_first_then_fifo(db_session):
    fam = Family(name="Order")
    db_session.add(fam)
    await db_session.flush()
    t0 = _now() - datetime.timedelta(minutes=10)

    def _job(priority: int, offset_min: int) -> AiJob:
        return AiJob(
            family_id=fam.id,
            kind=ai_queue.KIND_PARSE_DOCUMENT,
            payload={},
            priority=priority,
            created_at=t0 + datetime.timedelta(minutes=offset_min),
            scheduled_at=t0,
        )

    free_old = _job(ai_queue.PRIORITY_FREE, 0)
    premium_new = _job(ai_queue.PRIORITY_PREMIUM, 5)
    premium_newer = _job(ai_queue.PRIORITY_PREMIUM, 6)
    db_session.add_all([free_old, premium_new, premium_newer])
    await db_session.flush()

    # Premium beats an older free job; equal priority is FIFO.
    first = await ai_queue.claim_next_ai_job(db_session)
    assert first is not None and first.id == premium_new.id
    assert first.status == ai_queue.STATUS_RUNNING and first.attempts == 1
    second = await ai_queue.claim_next_ai_job(db_session)
    assert second is not None and second.id == premium_newer.id
    third = await ai_queue.claim_next_ai_job(db_session)
    assert third is not None and third.id == free_old.id
    assert await ai_queue.claim_next_ai_job(db_session) is None


@pytest.mark.asyncio
async def test_claim_respects_backoff_schedule(db_session):
    fam = Family(name="Backoff")
    db_session.add(fam)
    await db_session.flush()
    job = AiJob(
        family_id=fam.id,
        kind=ai_queue.KIND_PARSE_DOCUMENT,
        payload={},
        priority=0,
        created_at=_now(),
        scheduled_at=_now() + datetime.timedelta(minutes=5),
    )
    db_session.add(job)
    await db_session.flush()
    assert await ai_queue.claim_next_ai_job(db_session) is None
    later = _now() + datetime.timedelta(minutes=6)
    claimed = await ai_queue.claim_next_ai_job(db_session, now=later)
    assert claimed is not None and claimed.id == job.id


# --- Processing, retry, failure --------------------------------------------------------


@pytest.mark.asyncio
async def test_process_next_parses_document(client):
    token, unit_id = await _register(client, "queue-parse@example.com")
    doc_id = await _upload_txt(client, token, unit_id)

    async with _db.SessionLocal() as session:
        await ai_queue.enqueue_ai_job(
            session,
            family_id=uuid.UUID(unit_id),
            kind=ai_queue.KIND_PARSE_DOCUMENT,
            payload={"document_id": doc_id},
        )
        await session.commit()

    assert await ai_queue.process_next_ai_job(_db.SessionLocal) is True
    # Queue drained.
    assert await ai_queue.process_next_ai_job(_db.SessionLocal) is False

    async with _db.SessionLocal() as session:
        job = (
            await session.execute(
                AiJob.__table__.select().where(AiJob.family_id == uuid.UUID(unit_id))
            )
        ).first()
        assert job is not None and job.status == ai_queue.STATUS_DONE
        document = await session.get(Document, uuid.UUID(doc_id))
        assert document is not None and document.parse_status == ParseStatus.parsed


@pytest.mark.security_foundation
@pytest.mark.parametrize("code", ["parser_busy", "parser_unavailable"])
@pytest.mark.parametrize("exhausted", [False, True])
async def test_candidate_refusal_uses_durable_retry(client, monkeypatch, code, exhausted):
    from app.services import parser_algorithms
    from parser_runner.contract import ParserCode, ParserFailure

    token, unit_id = await _register(client, "candidate-retry@example.com")
    doc_id = uuid.UUID(await _upload_txt(client, token, unit_id))
    async with _db.SessionLocal() as session:
        document = await session.get(Document, doc_id)
        document.parse_status = ParseStatus.pending
        version = document.content_version
        queued = await ai_queue.enqueue_ai_job(
            session,
            family_id=uuid.UUID(unit_id),
            kind=ai_queue.KIND_PARSE_DOCUMENT,
            payload={"document_id": str(doc_id)},
        )
        job_id = queued.id
        await session.commit()

    original = parser_algorithms.extract_candidates_isolated
    calls = 0

    async def busy(*args, **kwargs):
        nonlocal calls
        calls += 1
        if exhausted or calls == 1:
            raise ParserFailure(ParserCode(code))
        return await original(*args, **kwargs)

    monkeypatch.setattr(parser_algorithms, "extract_candidates_isolated", busy)
    assert await ai_queue.process_next_ai_job(_db.SessionLocal)
    async with _db.SessionLocal() as session:
        job = await session.get(AiJob, job_id)
        assert job.status == ai_queue.STATUS_QUEUED
        assert job.attempts == 1
        document = await session.get(Document, doc_id)
        assert document.parse_status == ParseStatus.pending
        assert document.content_version == version
    assert not await ai_queue.process_next_ai_job(_db.SessionLocal)
    for attempt in range(2, (ai_queue.MAX_ATTEMPTS if exhausted else 2) + 1):
        assert await ai_queue.process_next_ai_job(
            _db.SessionLocal, now=_now() + datetime.timedelta(minutes=10 * attempt)
        )
    async with _db.SessionLocal() as session:
        job = await session.get(AiJob, job_id)
        document = await session.get(Document, doc_id)
        assert job.status == (ai_queue.STATUS_FAILED if exhausted else ai_queue.STATUS_DONE)
        assert document.parse_status == (ParseStatus.failed if exhausted else ParseStatus.parsed)
        assert calls == (ai_queue.MAX_ATTEMPTS if exhausted else 2)


@pytest.mark.asyncio
async def test_process_next_retries_then_fails(client):
    token, unit_id = await _register(client, "queue-fail@example.com")
    del token
    async with _db.SessionLocal() as session:
        await ai_queue.enqueue_ai_job(
            session, family_id=uuid.UUID(unit_id), kind="bogus_kind", payload={}
        )
        await session.commit()

    # Attempt 1: fails, requeued with backoff.
    assert await ai_queue.process_next_ai_job(_db.SessionLocal) is True
    async with _db.SessionLocal() as session:
        job = (await session.execute(AiJob.__table__.select())).first()
        assert job.status == ai_queue.STATUS_QUEUED
        assert job.attempts == 1
        assert "unknown ai job kind" in (job.error or "")

    # Backoff holds: nothing claimable right now.
    assert await ai_queue.process_next_ai_job(_db.SessionLocal) is False

    # Run the remaining attempts past their backoff windows -> failed for good.
    for attempt in range(2, ai_queue.MAX_ATTEMPTS + 1):
        later = _now() + datetime.timedelta(minutes=10 * attempt)
        assert await ai_queue.process_next_ai_job(_db.SessionLocal, now=later) is True
    async with _db.SessionLocal() as session:
        job = (await session.execute(AiJob.__table__.select())).first()
        assert job.status == ai_queue.STATUS_FAILED
        assert job.attempts == ai_queue.MAX_ATTEMPTS


@pytest.mark.asyncio
async def test_requeue_stale_running_jobs(db_session):
    fam = Family(name="Stale")
    db_session.add(fam)
    await db_session.flush()
    old = _now() - datetime.timedelta(hours=2)
    crashed = AiJob(
        family_id=fam.id,
        kind=ai_queue.KIND_PARSE_DOCUMENT,
        payload={},
        status=ai_queue.STATUS_RUNNING,
        attempts=1,
        created_at=old,
        scheduled_at=old,
        started_at=old,
    )
    exhausted = AiJob(
        family_id=fam.id,
        kind=ai_queue.KIND_PARSE_DOCUMENT,
        payload={},
        status=ai_queue.STATUS_RUNNING,
        attempts=ai_queue.MAX_ATTEMPTS,
        created_at=old,
        scheduled_at=old,
        started_at=old,
    )
    fresh = AiJob(
        family_id=fam.id,
        kind=ai_queue.KIND_PARSE_DOCUMENT,
        payload={},
        status=ai_queue.STATUS_RUNNING,
        attempts=1,
        created_at=_now(),
        scheduled_at=_now(),
        started_at=_now(),
    )
    db_session.add_all([crashed, exhausted, fresh])
    await db_session.flush()

    requeued = await ai_queue.requeue_stale_ai_jobs(db_session)
    assert requeued == 2
    assert crashed.status == ai_queue.STATUS_QUEUED
    assert exhausted.status == ai_queue.STATUS_FAILED
    assert exhausted.error == "worker died mid-run"
    # A recently-started job is left alone (it's genuinely running).
    assert fresh.status == ai_queue.STATUS_RUNNING


# --- Dispatcher: durable row + wake, inline fallback ------------------------------------


class _Pool:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.enqueued: list[str] = []

    async def enqueue_job(self, name: str, *args, **kwargs):
        if self.fail:
            raise ConnectionError("redis is down")
        self.enqueued.append(name)


@pytest.mark.asyncio
async def test_dispatcher_inserts_durable_row_and_wakes(client):
    token, unit_id = await _register(client, "queue-dispatch@example.com")
    doc_id = await _upload_txt(client, token, unit_id)

    pool = _Pool()
    dispatcher = ArqDispatcher(pool)
    from app.tasks import commit_and_run_followups

    async with _db.SessionLocal() as session:
        before = set(await session.scalars(select(AiJob.id)))
        document = await session.get(Document, uuid.UUID(doc_id))
        await dispatcher.parse_document(session, document)
        job_id = (set(await session.scalars(select(AiJob.id))) - before).pop()
        await commit_and_run_followups(session)

    assert pool.enqueued == ["ai_queue_wake"]
    async with _db.SessionLocal() as session:
        job = (await session.execute(AiJob.__table__.select().where(AiJob.id == job_id))).first()
        assert job is not None and job.status == ai_queue.STATUS_QUEUED
        version = (await session.get(Document, uuid.UUID(doc_id))).content_version
        assert _work(job) == {"document_id": doc_id, "content_version": version}
        assert job.dedup_key == f"parse_document:{doc_id}:{version}"


@pytest.mark.asyncio
async def test_failed_wake_never_parses_inline_and_the_sweep_recovers(client):
    """An ARQ wake failure leaves the committed row queued for ai_queue_sweep;
    it never runs the parser inside the producer's request."""
    token, unit_id = await _register(client, "queue-inline@example.com")
    doc_id = await _upload_txt(client, token, unit_id)

    dispatcher = ArqDispatcher(_Pool(fail=True))
    from app.tasks import commit_and_run_followups

    async with _db.SessionLocal() as session:
        before = set(await session.scalars(select(AiJob.id)))
        document = await session.get(Document, uuid.UUID(doc_id))
        document.parse_status = ParseStatus.pending
        version = document.content_version
        await dispatcher.parse_document(session, document)
        job_id = (set(await session.scalars(select(AiJob.id))) - before).pop()
        await commit_and_run_followups(session)

    async with _db.SessionLocal() as session:
        assert (await session.get(AiJob, job_id)).status == ai_queue.STATUS_QUEUED
        document = await session.get(Document, uuid.UUID(doc_id))
        assert document.parse_status == ParseStatus.pending
        assert document.content_version == version
    # The sweep's drain is the executor.
    assert await ai_queue.process_next_ai_job(_db.SessionLocal) is True
    async with _db.SessionLocal() as session:
        assert (await session.get(AiJob, job_id)).status == ai_queue.STATUS_DONE
        document = await session.get(Document, uuid.UUID(doc_id))
        assert document.parse_status == ParseStatus.parsed
        assert document.content_version == version + 1


# --- One version-bound durable preparation job ----------------------------


def _work(job) -> dict:
    """What to parse. The rest of the payload is the sealed ticket that opens the family's data."""
    return {name: job.payload[name] for name in ("document_id", "content_version")}


def _parse_key(doc_id: str, version: int) -> str:
    return f"parse_document:{doc_id}:{version}"


async def _parse_jobs(doc_id: str) -> list[AiJob]:
    async with _db.SessionLocal() as session:
        rows = await session.scalars(
            select(AiJob)
            .where(AiJob.kind == ai_queue.KIND_PARSE_DOCUMENT)
            .order_by(AiJob.created_at, AiJob.id)
        )
        return [job for job in rows if job.payload.get("document_id") == doc_id]


async def _keyed(doc_id: str) -> list[AiJob]:
    """Keyed jobs after the upload's own one: a new document is version 1 and the upload
    queued (and the inline test dispatcher already ran) that version's job."""
    return [
        job
        for job in await _parse_jobs(doc_id)
        if job.dedup_key and job.dedup_key != _parse_key(doc_id, 1)
    ]


async def _version(doc_id: str) -> int:
    async with _db.SessionLocal() as session:
        return (await session.get(Document, uuid.UUID(doc_id))).content_version


class _ParserSpy:
    """Counts actual parser runs (the unlocked preparation phase)."""

    def __init__(self, monkeypatch) -> None:
        from app.services import documents

        self.starts = 0
        real = documents.prepare_document_parse

        async def counted(*args, **kwargs):
            self.starts += 1
            return await real(*args, **kwargs)

        monkeypatch.setattr(documents, "prepare_document_parse", counted)


def _redis(pool) -> None:
    """The reparse wake rides the dispatcher's ARQ pool; ``None`` = no Redis at all."""
    from app.deps import get_dispatcher
    from app.main import app
    from app.tasks import InlineDispatcher

    app.dependency_overrides[get_dispatcher] = lambda: (
        InlineDispatcher() if pool is None else ArqDispatcher(pool)
    )


async def _reparse(client, token: str, unit_id: str, doc_id: str):
    return await client.post(
        f"/families/{unit_id}/documents/{doc_id}/reparse", headers=_auth(token)
    )


def _parse_row(unit_id: str, doc_id: str, version: int, **values) -> AiJob:
    return AiJob(
        family_id=uuid.UUID(unit_id),
        kind=ai_queue.KIND_PARSE_DOCUMENT,
        payload={"document_id": doc_id, "content_version": version},
        dedup_key=_parse_key(doc_id, version),
        **values,
    )


def test_dedup_key_is_a_unique_nullable_index():
    indexes = {index.name: index for index in AiJob.__table__.indexes}
    assert indexes["uq_ai_jobs_dedup_key"].unique is True
    assert [column.name for column in indexes["uq_ai_jobs_dedup_key"].columns] == ["dedup_key"]
    assert AiJob.__table__.c.dedup_key.nullable is True
    assert AiJob.__table__.c.dedup_key.type.length == 100


@pytest.mark.asyncio
@pytest.mark.parametrize("wake", ["none", "ok", "fail"])
async def test_reparse_queues_one_durable_job_per_version_and_never_parses_inline(
    client, monkeypatch, wake
):
    token, unit_id = await _register(client, f"reparse-once-{wake}@example.com")
    doc_id = await _upload_txt(client, token, unit_id)
    pool = None if wake == "none" else _Pool(fail=wake == "fail")
    _redis(pool)
    parser = _ParserSpy(monkeypatch)
    version = await _version(doc_id)
    responses = [await _reparse(client, token, unit_id, doc_id) for _ in range(3)]
    assert [response.status_code for response in responses] == [200, 200, 200]
    assert {response.json()["parse_status"] for response in responses} == {"pending"}
    assert parser.starts == 0
    (job,) = await _keyed(doc_id)
    assert job.status == ai_queue.STATUS_QUEUED
    assert job.dedup_key == _parse_key(doc_id, version)
    assert _work(job) == {"document_id": doc_id, "content_version": version}
    if wake == "ok":
        assert pool.enqueued == ["ai_queue_wake"]  # only the newly queued transition wakes
    assert await ai_queue.process_next_ai_job(_db.SessionLocal) is True
    assert await ai_queue.process_next_ai_job(_db.SessionLocal) is False
    assert parser.starts == 1
    assert await _version(doc_id) == version + 1


@pytest.mark.asyncio
async def test_duplicate_reparse_keeps_attempts_and_document_state(client):
    token, unit_id = await _register(client, "reparse-dup@example.com")
    doc_id = await _upload_txt(client, token, unit_id)
    _redis(None)
    assert (await _reparse(client, token, unit_id, doc_id)).status_code == 200
    (job,) = await _keyed(doc_id)
    async with _db.SessionLocal() as session:
        stored = await session.get(AiJob, job.id)
        stored.status = ai_queue.STATUS_RUNNING
        stored.attempts = 2
        document = await session.get(Document, uuid.UUID(doc_id))
        document.extracted_count = 4
        await session.commit()
    again = await _reparse(client, token, unit_id, doc_id)
    assert again.status_code == 200
    assert again.json()["extracted_count"] == 4  # a duplicate resets nothing
    async with _db.SessionLocal() as session:
        stored = await session.get(AiJob, job.id)
        assert (stored.status, stored.attempts) == (ai_queue.STATUS_RUNNING, 2)
    assert len(await _keyed(doc_id)) == 1


@pytest.mark.asyncio
async def test_done_job_at_an_old_version_leaves_a_new_row_for_the_current_one(client):
    token, unit_id = await _register(client, "reparse-done-old@example.com")
    doc_id = await _upload_txt(client, token, unit_id)
    _redis(None)
    old = await _version(doc_id)
    async with _db.SessionLocal() as session:
        session.add(_parse_row(unit_id, doc_id, old, status=ai_queue.STATUS_DONE, attempts=1))
        document = await session.get(Document, uuid.UUID(doc_id))
        document.content_version = old + 1  # a later extraction moved the document on
        await session.commit()
    response = await _reparse(client, token, unit_id, doc_id)
    assert response.status_code == 200
    assert response.json()["parse_status"] == "pending"
    keyed = {job.dedup_key: job for job in await _keyed(doc_id)}
    assert set(keyed) == {_parse_key(doc_id, old), _parse_key(doc_id, old + 1)}
    assert keyed[_parse_key(doc_id, old)].status == ai_queue.STATUS_DONE
    assert keyed[_parse_key(doc_id, old + 1)].status == ai_queue.STATUS_QUEUED


@pytest.mark.asyncio
async def test_done_job_at_the_current_version_is_requeued_in_place(client, monkeypatch):
    """A done row at the CURRENT version applied no output (a successful
    apply always bumps the version), so Prepare must not be a silent no-op."""
    token, unit_id = await _register(client, "reparse-done@example.com")
    doc_id = await _upload_txt(client, token, unit_id)
    _redis(None)
    version = await _version(doc_id)
    async with _db.SessionLocal() as session:
        done = _parse_row(unit_id, doc_id, version, status=ai_queue.STATUS_DONE, attempts=1)
        session.add(done)
        await session.commit()
        done_id = done.id
    parser = _ParserSpy(monkeypatch)
    response = await _reparse(client, token, unit_id, doc_id)
    assert response.status_code == 200
    assert response.json()["parse_status"] == "pending"
    (job,) = await _keyed(doc_id)
    assert (job.id, job.status, job.attempts) == (done_id, ai_queue.STATUS_QUEUED, 0)
    assert parser.starts == 0
    assert await ai_queue.process_next_ai_job(_db.SessionLocal) is True
    assert parser.starts == 1
    assert await _version(doc_id) == version + 1


@pytest.mark.asyncio
async def test_explicit_retry_of_a_failed_job_reuses_its_row(client):
    token, unit_id = await _register(client, "reparse-failed@example.com")
    doc_id = await _upload_txt(client, token, unit_id)
    _redis(None)
    version = await _version(doc_id)
    async with _db.SessionLocal() as session:
        failed = _parse_row(
            unit_id,
            doc_id,
            version,
            status=ai_queue.STATUS_FAILED,
            attempts=ai_queue.MAX_ATTEMPTS,
            error="parse_failed",
        )
        session.add(failed)
        await session.commit()
        failed_id = failed.id
    response = await _reparse(client, token, unit_id, doc_id)
    assert response.status_code == 200
    assert response.json()["parse_status"] == "pending"
    (job,) = await _keyed(doc_id)
    assert (job.id, job.status, job.attempts, job.error) == (
        failed_id,
        ai_queue.STATUS_QUEUED,
        0,
        None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [False, True])
async def test_legacy_parse_rows_are_adopted_and_duplicates_retired(client, monkeypatch, running):
    token, unit_id = await _register(client, f"reparse-legacy-{running}@example.com")
    doc_id = await _upload_txt(client, token, unit_id)
    _redis(None)
    version = await _version(doc_id)
    base = _now() - datetime.timedelta(minutes=5)
    async with _db.SessionLocal() as session:
        rows = [
            AiJob(
                family_id=uuid.UUID(unit_id),
                kind=ai_queue.KIND_PARSE_DOCUMENT,
                payload={"document_id": doc_id},
                status=ai_queue.STATUS_QUEUED,
                created_at=base + datetime.timedelta(seconds=index),
            )
            for index in range(3)
        ]
        if running:
            rows[2].status = ai_queue.STATUS_RUNNING
            rows[2].attempts = 1
            rows[2].started_at = _now()
        session.add_all(rows)
        await session.commit()
        ids = [row.id for row in rows]
    parser = _ParserSpy(monkeypatch)
    assert (await _reparse(client, token, unit_id, doc_id)).status_code == 200
    adopted_id = ids[2] if running else ids[0]
    async with _db.SessionLocal() as session:
        jobs = {job_id: await session.get(AiJob, job_id) for job_id in ids}
    adopted = jobs.pop(adopted_id)
    assert adopted.dedup_key == _parse_key(doc_id, version)
    assert _work(adopted) == {"document_id": doc_id, "content_version": version}
    assert adopted.status == (ai_queue.STATUS_RUNNING if running else ai_queue.STATUS_QUEUED)
    assert {(job.status, job.error, job.dedup_key) for job in jobs.values()} == {
        (ai_queue.STATUS_DONE, "superseded", None)
    }
    assert len(await _keyed(doc_id)) == 1
    assert parser.starts == 0


@pytest.mark.asyncio
async def test_every_producer_shares_the_one_version_key(client):
    """Upload/scan-completion/filing (the dispatcher) and reparse dedupe on one key."""
    from app.tasks import InlineDispatcher

    token, unit_id = await _register(client, "producers-one-key@example.com")
    doc_id = await _upload_txt(client, token, unit_id)
    _redis(None)
    version = await _version(doc_id)
    dispatcher = InlineDispatcher()
    async with _db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(doc_id))
        await dispatcher.parse_document(session, document)
        await dispatcher.parse_document(session, document)
        session.info.pop("crypto_followups", None)  # only the committed rows matter here
        await session.commit()
        session.info.pop("committed_crypto_followups", None)
    assert (await _reparse(client, token, unit_id, doc_id)).status_code == 200
    assert [job.dedup_key for job in await _keyed(doc_id)] == [_parse_key(doc_id, version)]


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_a_stale_version_job_never_applies(client, monkeypatch, failed):
    """A job for version N that finishes after the document moved to N+1 withholds its
    output — successful text and a failure status alike."""
    from app.services import documents

    token, unit_id = await _register(client, f"stale-version-{failed}@example.com")
    doc_id = await _upload_txt(client, token, unit_id)
    _redis(None)
    assert (await _reparse(client, token, unit_id, doc_id)).status_code == 200
    version = await _version(doc_id)
    real = documents.prepare_document_parse

    async def newer_extraction_lands_first(*args, **kwargs):
        async with _db.SessionLocal() as session:
            document = await session.get(Document, uuid.UUID(doc_id))
            document.content_version = version + 1
            document.parse_status = ParseStatus.parsed
            document.extracted_count = 9
            await session.commit()
        if failed:
            raise RuntimeError("synthetic parser failure")
        return await real(*args, **kwargs)

    monkeypatch.setattr(documents, "prepare_document_parse", newer_extraction_lands_first)
    assert await ai_queue.process_next_ai_job(_db.SessionLocal) is True
    async with _db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(doc_id))
        assert (document.content_version, document.parse_status, document.extracted_count) == (
            version + 1,
            ParseStatus.parsed,
            9,
        )


@pytest.mark.asyncio
async def test_a_stale_version_job_never_reads_the_source(client, monkeypatch):
    """Version is checked before the raw file is read, not only before apply."""
    token, unit_id = await _register(client, "stale-before-read@example.com")
    doc_id = await _upload_txt(client, token, unit_id)
    _redis(None)
    assert (await _reparse(client, token, unit_id, doc_id)).status_code == 200
    async with _db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(doc_id))
        document.content_version += 1
        await session.commit()
    parser = _ParserSpy(monkeypatch)
    assert await ai_queue.process_next_ai_job(_db.SessionLocal) is True
    assert parser.starts == 0


@pytest.mark.asyncio
async def test_a_later_version_can_prepare_again(client):
    token, unit_id = await _register(client, "reparse-next-version@example.com")
    doc_id = await _upload_txt(client, token, unit_id)
    _redis(None)
    first = await _version(doc_id)
    assert (await _reparse(client, token, unit_id, doc_id)).status_code == 200
    assert await ai_queue.process_next_ai_job(_db.SessionLocal) is True
    assert (await _reparse(client, token, unit_id, doc_id)).status_code == 200
    assert sorted(job.dedup_key for job in await _keyed(doc_id)) == [
        _parse_key(doc_id, first),
        _parse_key(doc_id, first + 1),
    ]


@pytest.mark.asyncio
async def test_reparse_rollback_leaves_no_job_and_no_wake(client, monkeypatch):
    from app.api import documents as document_api

    token, unit_id = await _register(client, "reparse-rollback@example.com")
    doc_id = await _upload_txt(client, token, unit_id)
    pool = _Pool()
    _redis(pool)
    before = len(await _parse_jobs(doc_id))

    async def explode(*args, **kwargs):
        raise RuntimeError("synthetic failure after enqueue, before commit")

    monkeypatch.setattr(document_api, "commit_and_run_followups", explode)
    assert (await _reparse(client, token, unit_id, doc_id)).status_code == 500
    assert len(await _parse_jobs(doc_id)) == before
    assert pool.enqueued == []
