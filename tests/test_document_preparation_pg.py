"""One version-bound durable preparation job on real PostgreSQL + Redis.

Every test needs the strict lane's disposable stores (``DM_TEST_DATABASE_URL`` and
``DM_TEST_REDIS_URL``); without them they skip, which is unexecuted evidence, not GREEN.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select, text

from app.models.ai_job import AiJob
from app.models.document import Document, ParseStatus
from tests.foreground_cases import CHANGES, make_preparation_case

pytestmark = [pytest.mark.asyncio, pytest.mark.pg_race, pytest.mark.foundation_redis]


@pytest.mark.parametrize("first", ["left", "right"])
async def test_reparse_deduplicates_committed_version(
    pg_client, pg_race, foreground_redis, monkeypatch, first
):
    case = await make_preparation_case(pg_client, pg_race, foreground_redis, monkeypatch)
    version = await case.version()
    responses = await case.race_reparse(first=first, witness=pg_race.assert_blocked)
    assert [response.status_code for response in responses] == [200, 200]
    jobs = await case.jobs()
    assert len(jobs) == 1
    assert jobs[0].payload["content_version"] == version
    assert jobs[0].dedup_key == f"parse_document:{case.document_id}:{version}"
    assert case.parser_starts == 0
    # A third observer sees one key at the current version after both commits.
    async with pg_race.observer() as session:
        keys = list(
            await session.scalars(
                select(AiJob.dedup_key).where(AiJob.dedup_key.like(f"%{case.document_id}:%"))
            )
        )
        assert keys.count(f"parse_document:{case.document_id}:{version}") == 1
    assert await case.run_one() is True
    assert await case.run_one() is False
    assert case.parser_starts == 1


async def test_reparse_race_holds_when_the_upload_parse_never_applied(
    pg_client, pg_race, foreground_redis, monkeypatch
):
    """A slow or failed inline parse at upload leaves the version at its start; the race
    fixture must still hand the reparse race a document whose version moved past the upload's
    own ``:1`` row (hosted-lane flake: 200/200 but ``jobs()`` found nothing)."""
    from app.services import ai_queue

    async def parse_never_runs(*args, **kwargs):
        return False

    with monkeypatch.context() as upload_only:
        upload_only.setattr(ai_queue, "process_next_ai_job", parse_never_runs)
        case = await make_preparation_case(pg_client, pg_race, foreground_redis, monkeypatch)
    version = await case.version()
    assert version >= 2
    responses = await case.race_reparse(first="left", witness=pg_race.assert_blocked)
    assert [response.status_code for response in responses] == [200, 200]
    (job,) = await case.jobs()
    assert job.dedup_key == f"parse_document:{case.document_id}:{version}"
    assert case.parser_starts == 0


async def test_failed_wake_is_recovered_by_the_sweep(
    pg_client, pg_race, foreground_redis, monkeypatch
):
    from app.deps import get_dispatcher
    from app.main import app
    from app.tasks import ArqDispatcher

    class LostWake:
        async def enqueue_job(self, *args, **kwargs):
            raise ConnectionError("synthetic wake loss")

    case = await make_preparation_case(pg_client, pg_race, foreground_redis, monkeypatch)
    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(LostWake())
    response = await case.reparse()
    assert response.status_code == 200
    assert response.json()["parse_status"] == "pending"
    (job,) = await case.jobs()
    assert job.status == "queued"
    assert case.parser_starts == 0
    # Redis flush + worker restart: the committed row is the queue; the drain recovers it.
    await foreground_redis.flushdb()
    assert await case.run_one() is True
    assert case.parser_starts == 1


async def test_producer_rollback_commits_no_job_and_no_wake(
    pg_client, pg_race, foreground_redis, monkeypatch
):
    from app.api import documents as document_api

    case = await make_preparation_case(pg_client, pg_race, foreground_redis, monkeypatch)
    queued_before = await foreground_redis.zcard(foreground_redis.default_queue_name)

    async def explode(*args, **kwargs):
        raise RuntimeError("synthetic failure before commit")

    monkeypatch.setattr(document_api, "commit_and_run_followups", explode)
    assert (await case.reparse()).status_code == 500
    assert await case.jobs() == []
    assert await foreground_redis.zcard(foreground_redis.default_queue_name) == queued_before


async def test_reclaimed_stale_worker_cannot_apply(
    pg_client, pg_race, foreground_redis, monkeypatch
):
    """A worker whose claim was reclaimed by the stale sweep never applies its output."""
    from app.services import ai_queue, documents

    case = await make_preparation_case(pg_client, pg_race, foreground_redis, monkeypatch)
    assert (await case.reparse()).status_code == 200
    real = documents.prepare_document_parse
    parked = asyncio.Event()
    release = asyncio.Event()

    async def slow(*args, **kwargs):
        parked.set()
        await release.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(documents, "prepare_document_parse", slow)
    old_worker = asyncio.create_task(case.run_one())
    try:
        async with asyncio.timeout(pg_race.watchdog_seconds):
            await parked.wait()
            (job,) = await case.jobs()
            async with pg_race.observer() as session:
                stored = await session.get(AiJob, job.id)
                stored.status = ai_queue.STATUS_QUEUED  # the sweep reclaimed it
                stored.attempts += 1
                await session.commit()
            release.set()
            assert await old_worker is True
    finally:
        release.set()
        await asyncio.gather(old_worker, return_exceptions=True)
    async with pg_race.observer() as session:
        document = await session.get(Document, case.document_id)
        await session.refresh(document, ["text_ciphertext"])
        assert document.text_ciphertext is None  # stale claim published nothing
        assert document.parse_status == ParseStatus.pending


@pytest.mark.parametrize("change", CHANGES)
async def test_change_before_apply_withholds_stale_output(
    pg_client, pg_race, foreground_redis, monkeypatch, change
):
    """Park the worker after its raw read, before runner completion; commit the change;
    then nothing stale (text, candidates, count, status or version) is published."""
    from app.services import documents

    case = await make_preparation_case(pg_client, pg_race, foreground_redis, monkeypatch)
    assert (await case.reparse()).status_code == 200
    real = documents.prepare_document_parse
    parked = asyncio.Event()
    release = asyncio.Event()

    async def parked_prepare(*args, **kwargs):
        parked.set()
        await release.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(documents, "prepare_document_parse", parked_prepare)
    worker = asyncio.create_task(case.run_one())
    try:
        async with asyncio.timeout(pg_race.watchdog_seconds):
            await parked.wait()
            await case.change(change)
            async with pg_race.observer() as session:
                before = await session.get(Document, case.document_id)
                snapshot = (
                    None
                    if before is None
                    else (before.content_version, before.parse_status, before.extracted_count)
                )
            release.set()
            assert await worker is True
    finally:
        release.set()
        await asyncio.gather(worker, return_exceptions=True)
    async with pg_race.observer() as session:
        after = await session.get(Document, case.document_id)
        if snapshot is None:
            assert after is None
        else:
            assert (after.content_version, after.parse_status, after.extracted_count) == snapshot
            await session.refresh(after, ["text_ciphertext", "llm_candidates_ciphertext"])
            assert after.text_ciphertext is None
            assert after.llm_candidates_ciphertext is None


async def test_apply_first_holds_the_family_lock_and_delete_wins(
    pg_client, pg_race, foreground_redis, monkeypatch
):
    """Apply holds the family lock through commit; a concurrent delete is witnessed blocked
    on the worker's backend, then commits after it and its retirement wins."""
    from app.api import documents as document_api
    from app.services import ai_queue

    case = await make_preparation_case(pg_client, pg_race, foreground_redis, monkeypatch)
    assert (await case.reparse()).status_code == 200
    real_run = ai_queue.run_ai_job
    holder: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    waiter: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    release = asyncio.Event()

    async def applied_then_parked(session, *args, **kwargs):
        result = await real_run(session, *args, **kwargs)
        holder.set_result(await session.scalar(text("SELECT pg_backend_pid()")))
        await release.wait()  # still inside the apply transaction, family lock held
        return result

    real_lock = document_api.lock_source_egress_families

    async def observed_lock(session, *args, **kwargs):
        if holder.done() and not waiter.done():
            waiter.set_result(await session.scalar(text("SELECT pg_backend_pid()")))
        return await real_lock(session, *args, **kwargs)

    monkeypatch.setattr(ai_queue, "run_ai_job", applied_then_parked)
    monkeypatch.setattr(document_api, "lock_source_egress_families", observed_lock)
    worker = asyncio.create_task(case.run_one())
    deleting = None
    try:
        async with asyncio.timeout(pg_race.watchdog_seconds):
            holder_pid = await holder
            deleting = asyncio.create_task(case.change("delete"))
            await pg_race.assert_blocked(await waiter, holder_pid)
            release.set()
            assert await worker is True
            await deleting
    finally:
        release.set()
        pending = [task for task in (worker, deleting) if task is not None]
        await asyncio.gather(*pending, return_exceptions=True)
    async with pg_race.observer() as session:
        assert await session.get(Document, case.document_id) is None


async def test_concurrent_producers_share_one_current_version_job(
    pg_client, pg_race, foreground_redis, monkeypatch
):
    """Upload/scan-completion (the dispatcher) and reparse racing on one version: one row."""
    from app.tasks import InlineDispatcher

    case = await make_preparation_case(pg_client, pg_race, foreground_redis, monkeypatch)
    version = await case.version()

    async def dispatcher_producer():
        async with pg_race.participant("scan-completion") as actor:
            from app.security.locks import acquire_family_crypto_lock

            await acquire_family_crypto_lock(
                actor.session, uuid.UUID(case.family_id), blocking=True
            )
            document = await actor.session.get(Document, case.document_id)
            await InlineDispatcher().parse_document(actor.session, document)
            actor.session.info.pop("crypto_followups", None)
            await actor.session.commit()
            actor.session.info.pop("committed_crypto_followups", None)

    results = await pg_race.run(dispatcher_producer, case.reparse)
    assert results[1].status_code == 200
    jobs = await case.jobs()
    assert [job.dedup_key for job in jobs] == [f"parse_document:{case.document_id}:{version}"]
