"""Real PostgreSQL lock ordering and delayed parse-snapshot regressions."""

import asyncio
import datetime
import uuid

import pytest
from sqlalchemy import select, text

from app import db
from app.api import documents as document_api
from app.models.document import Document, ParseStatus
from app.security.locks import acquire_family_crypto_lock
from tests.test_document_review import panel_body, pause_parsers, review_document
from tests.test_documents import _auth

pytestmark = pytest.mark.asyncio


async def saved_review_document(client):
    token, family, member, document_id = await review_document(client)
    panel = await client.post(
        f"/families/{family}/lab-panels", json=panel_body(member, document_id), headers=_auth(token)
    )
    assert panel.status_code == 201, panel.text
    return token, family, document_id, panel.json()


async def assert_panel_unchanged(client, token, family, panel):
    response = await client.get(f"/families/{family}/lab-panels", headers=_auth(token))
    assert response.status_code == 200
    assert response.json() == [panel]


@pytest.mark.pg_race
@pytest.mark.parametrize("version", [7, 8], ids=["queued-before-bump", "new-parsed-generation"])
async def test_reparse_holder_rejects_waiting_completion(pg_client, pg_race, monkeypatch, version):
    token, family, document_id, panel = await saved_review_document(pg_client)
    observed_pid = asyncio.get_running_loop().create_future()
    original_lock = document_api.lock_source_egress_families

    async def observed_lock(session, *args, **kwargs):
        pid = await session.scalar(text("SELECT pg_backend_pid()"))
        if not observed_pid.done():
            observed_pid.set_result(pid)
        return await original_lock(session, *args, **kwargs)

    monkeypatch.setattr(document_api, "lock_source_egress_families", observed_lock)
    async with asyncio.timeout(pg_race.watchdog_seconds):
        async with pg_race.participant("reparse") as holder:
            await acquire_family_crypto_lock(holder.session, uuid.UUID(family), blocking=True)
            document = await holder.session.get(Document, uuid.UUID(document_id))
            document.parse_status = ParseStatus.pending if version == 7 else ParseStatus.parsed
            document.content_version = version
            document.extraction_reviewed_at = None
            document.extraction_review_method = None
            await holder.session.flush()
            request = asyncio.create_task(
                pg_client.patch(
                    f"/families/{family}/documents/{document_id}",
                    json={"extraction_reviewed": True, "review_version": 7},
                    headers=_auth(token),
                )
            )
            try:
                waiter_pid = await observed_pid
                assert waiter_pid != holder.pid
                await pg_race.assert_blocked(waiter_pid, holder.pid)
                await holder.session.commit()
                response = await request
            finally:
                if not request.done():
                    request.cancel()
                await asyncio.gather(request, return_exceptions=True)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "document_review_changed"
    async with pg_race.observer() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        assert document.content_version == version
        assert document.parse_status == (
            ParseStatus.pending if version == 7 else ParseStatus.parsed
        )
        assert document.extraction_reviewed_at is None
        assert document.extraction_review_method is None
    await assert_panel_unchanged(pg_client, token, family, panel)


@pytest.mark.pg_race
@pytest.mark.parametrize("second", ["completion", "reparse"])
async def test_completion_holder_serializes_second_writer(pg_client, pg_race, monkeypatch, second):
    token, family, document_id, panel = await saved_review_document(pg_client)
    url = f"/families/{family}/documents/{document_id}"
    ready = asyncio.get_running_loop().create_future()
    waiter = asyncio.get_running_loop().create_future()
    release = asyncio.Event()
    original_audit = document_api.record_audit
    original_lock = document_api.lock_source_egress_families

    async def paused_audit(session, **kwargs):
        result = await original_audit(session, **kwargs)
        if not ready.done():
            ready.set_result(await session.scalar(text("SELECT pg_backend_pid()")))
            await release.wait()
        return result

    async def observed_lock(session, *args, **kwargs):
        pid = await session.scalar(text("SELECT pg_backend_pid()"))
        if ready.done() and not waiter.done():
            waiter.set_result(pid)
        return await original_lock(session, *args, **kwargs)

    monkeypatch.setattr(document_api, "record_audit", paused_audit)
    monkeypatch.setattr(document_api, "lock_source_egress_families", observed_lock)
    tasks = []
    async with asyncio.timeout(pg_race.watchdog_seconds):
        try:
            first = asyncio.create_task(
                pg_client.patch(
                    url,
                    json={"extraction_reviewed": True, "review_version": 7},
                    headers=_auth(token),
                )
            )
            tasks.append(first)
            holder_pid = await ready
            if second == "completion":
                other = asyncio.create_task(
                    pg_client.patch(
                        url,
                        json={"extraction_reviewed": True, "review_version": 7},
                        headers=_auth(token),
                    )
                )
            else:
                other = asyncio.create_task(pg_client.post(f"{url}/reparse", headers=_auth(token)))
            tasks.append(other)
            waiter_pid = await waiter
            assert waiter_pid != holder_pid
            await pg_race.assert_blocked(waiter_pid, holder_pid)
            release.set()
            completed, response = await asyncio.gather(first, other)
        finally:
            release.set()
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    assert completed.status_code == response.status_code == 200
    async with pg_race.observer() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        if second == "completion":
            assert (
                response.json()["extraction_reviewed_at"]
                == completed.json()["extraction_reviewed_at"]
            )
            assert document.extraction_reviewed_at == datetime.datetime.fromisoformat(
                completed.json()["extraction_reviewed_at"]
            )
            assert document.extraction_review_method == "explicit"
            assert document.content_version == 7
        else:
            assert document.extraction_reviewed_at is None
            assert document.extraction_review_method is None
            # A reparse only queues the one durable job and clears the review; the
            # content version moves when that job lands, never in the request.
            assert document.parse_status == ParseStatus.pending
            assert document.content_version == 7
    await assert_panel_unchanged(pg_client, token, family, panel)


@pytest.mark.pg_race
@pytest.mark.parametrize("operation", ["extract", "lab-extract"])
@pytest.mark.parametrize("stored_text", [True, False], ids=["stored", "legacy-null"])
async def test_delayed_preview_rejects_changed_snapshot_version(
    pg_client, pg_race, monkeypatch, operation, stored_text
):
    await delayed_preview_rejects_changed_snapshot_version(
        pg_client, pg_race, monkeypatch, operation, stored_text
    )


@pytest.mark.parametrize("operation", ["extract", "lab-extract"])
@pytest.mark.parametrize("stored_text", [True, False], ids=["stored", "legacy-null"])
async def test_delayed_preview_rejects_changed_snapshot_version_sqlite(
    client, monkeypatch, operation, stored_text
):
    await delayed_preview_rejects_changed_snapshot_version(
        client, None, monkeypatch, operation, stored_text
    )


async def delayed_preview_rejects_changed_snapshot_version(
    client, pg_race, monkeypatch, operation, stored_text
):
    observer = pg_race.observer if pg_race else db.SessionLocal
    token, family, document_id, panel = await saved_review_document(client)
    url = f"/families/{family}/documents/{document_id}"
    read = asyncio.Event()
    release = asyncio.Event()
    original_candidates = document_api.review_candidates_isolated
    if not stored_text:
        # A legacy NULL extraction refuses before any unlocked phase exists.
        async with observer() as session:
            document = await session.get(Document, uuid.UUID(document_id))
            document.text_ciphertext = None
            await session.commit()
        refused = await client.post(f"{url}/{operation}", headers=_auth(token))
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["code"] == "extraction_not_ready"
        await assert_panel_unchanged(client, token, family, panel)
        return

    async def paused_prepare(text, *args, **kwargs):
        # The stored-text candidate runner is the preview's only unlocked phase now.
        prepared = await original_candidates(text, *args, **kwargs)
        read.set()
        await release.wait()
        return prepared

    monkeypatch.setattr(document_api, "review_candidates_isolated", paused_prepare)
    async with asyncio.timeout(pg_race.watchdog_seconds if pg_race else 5):
        request = asyncio.create_task(client.post(f"{url}/{operation}", headers=_auth(token)))
        try:
            await read.wait()
            if pg_race:
                # Preparation owns neither the family lock nor the target row.
                async with observer() as probe:
                    assert await acquire_family_crypto_lock(probe, uuid.UUID(family))
                    assert await probe.scalar(
                        select(Document.id)
                        .where(Document.id == uuid.UUID(document_id))
                        .with_for_update(nowait=True)
                    ) == uuid.UUID(document_id)
                    await probe.rollback()
            reparsed = await client.post(f"{url}/reparse", headers=_auth(token))
            assert reparsed.status_code == 200, reparsed.text
            # Reparse only queues; the worker's parse moves the version.
            import app.db as _appdb
            from app.models.ai_job import AiJob
            from app.services.ai_queue import process_next_ai_job

            # This document's job only: the queue is shared with every earlier test.
            async with observer() as session:
                job_id = await session.scalar(
                    select(AiJob.id).where(AiJob.dedup_key == f"parse_document:{document_id}:7")
                )
            assert job_id is not None
            assert await process_next_ai_job(_appdb.SessionLocal, job_id=job_id) is True
            current = await client.get(url, headers=_auth(token))
            assert current.json()["extraction_review_version"] == 8
            release.set()
            preview = await request
        finally:
            release.set()
            if asyncio.current_task().cancelling() and not request.done():
                request.cancel()
            await asyncio.gather(request, return_exceptions=True)
    assert preview.status_code == 409, preview.text
    assert preview.json()["detail"] == "The document changed. Please open it again."
    refused = await client.patch(
        url, json={"extraction_reviewed": True, "review_version": 7}, headers=_auth(token)
    )
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "document_review_changed"
    async with observer() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        assert document.content_version == 8
        assert document.extraction_reviewed_at is None
        assert document.extraction_review_method is None
    await assert_panel_unchanged(client, token, family, panel)


@pytest.mark.pg_race
@pytest.mark.parametrize("complete_between", [False, True])
async def test_overlapping_parsers_revalidate_after_family_lock(
    pg_client, pg_race, monkeypatch, complete_between
):
    from app.models.audit import AuditAction
    from app.security.principal import Principal
    from app.services import documents
    from tests.device_transport import open_family_cipher

    token, family, document_id, panel = await saved_review_document(pg_client)
    url = f"/families/{family}/documents/{document_id}"
    ready, extract = pause_parsers(monkeypatch)
    holder_pid = asyncio.get_running_loop().create_future()
    waiter_pid = asyncio.get_running_loop().create_future()
    release = asyncio.Event()
    pids = {}
    original_lock = documents.lock_source_egress_families
    original_audit = documents.record_audit

    async def paused_audit(session, **kwargs):
        result = await original_audit(session, **kwargs)
        target = AuditAction.document_update if complete_between else AuditAction.document_parse
        if kwargs["action"] == target and not holder_pid.done():
            holder_pid.set_result(await session.scalar(text("SELECT pg_backend_pid()")))
            await release.wait()
        return result

    async def observed_lock(session, *args, **kwargs):
        if (
            asyncio.current_task().get_name() == "second-parser"
            and ready["second-parser"].is_set()
            and not waiter_pid.done()
        ):
            waiter_pid.set_result(await session.scalar(text("SELECT pg_backend_pid()")))
        return await original_lock(session, *args, **kwargs)

    monkeypatch.setattr(documents, "lock_source_egress_families", observed_lock)
    monkeypatch.setattr(documents, "record_audit", paused_audit)
    monkeypatch.setattr(document_api, "record_audit", paused_audit)
    principal = Principal.worker("review-test")

    async def parse(name):
        async with pg_race.participant(name) as participant:
            pids[name] = participant.pid
            cached = await participant.session.get(Document, uuid.UUID(document_id))
            assert cached.content_version == 7
            assert cached.extraction_reviewed_at is None
            assert cached.extraction_review_method is None
            result = await documents.parse_document(participant.session, cached.id, principal)
            assert result == ParseStatus.parsed
            await participant.session.commit()

    tasks = []
    async with asyncio.timeout(pg_race.watchdog_seconds):
        try:
            tasks = [asyncio.create_task(parse(name), name=name) for name in ready]
            await asyncio.gather(*(event.wait() for event in ready.values()))
            assert pids["first-parser"] != pids["second-parser"]
            extract["first-parser"].set()
            if complete_between:
                await tasks[0]
                completion = asyncio.create_task(
                    pg_client.patch(
                        url,
                        json={"extraction_reviewed": True, "review_version": 8},
                        headers=_auth(token),
                    )
                )
                tasks.append(completion)
            holder = await holder_pid
            extract["second-parser"].set()
            waiter = await waiter_pid
            assert waiter == pids["second-parser"]
            assert waiter != holder
            await pg_race.assert_blocked(waiter, holder)
            release.set()
            await asyncio.gather(*tasks)
            if complete_between:
                assert completion.result().status_code == 200, completion.result().text
                assert completion.result().json()["extraction_review_method"] == "explicit"
        finally:
            release.set()
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async with pg_race.observer() as session:
        current = await session.get(Document, uuid.UUID(document_id))
        await session.refresh(current, ["text_ciphertext"])
        async with open_family_cipher(
            session, current.family_id, principal, reason="verify synthetic parse"
        ) as cipher:
            assert cipher.decrypt_str(
                current.text_ciphertext, context=current.aad_context("text_ciphertext")
            ) == ("Weight 81 kg")
        if complete_between:
            assert current.extraction_reviewed_at is not None
            assert current.extraction_review_method == "explicit"
        else:
            assert current.extraction_reviewed_at is None
            assert current.extraction_review_method is None
        assert current.content_version == 8
    refused = await pg_client.patch(
        url, json={"extraction_reviewed": True, "review_version": 7}, headers=_auth(token)
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "document_review_changed"
    await assert_panel_unchanged(pg_client, token, family, panel)
