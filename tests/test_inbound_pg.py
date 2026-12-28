"""Real PostgreSQL transactions for Email-in's concurrency guarantees.

The pg_client fixture requires an Alembic-migrated database and skips on SQLite.
Events/barriers select the interleaving; pg_blocking_pids proves actual contention.
No production locks, commits, crypto, or purge operations are replaced with doubles.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, event, func, select, text, update
from sqlalchemy.orm import undefer

import app.db as db
from app.models.ai_job import AiJob
from app.models.audit import AuditAction, AuditLog
from app.models.document import (
    Document,
    DocumentCollection,
    DocumentType,
    ParseStatus,
    ScanStatus,
)
from app.models.family import Family
from app.models.family_key import FamilyKey
from app.models.idempotency import IdempotencyKey
from app.models.inbound_mail import (
    OPEN_STATUSES,
    InboundAddress,
    InboundMessage,
    InboundStatus,
    InboundVia,
    TrustedSender,
    TrustedSenderOrigin,
)
from app.models.insurance import InsuranceClaim, InsurancePolicy, MedicalExpense
from app.models.schedule import Notification
from app.models.supplement import Supplement, SupplementIntake
from app.models.user import User
from app.schemas import SupplementCreate
from app.security import rotation
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services import blob_mutation, extract_llm
from app.services import documents as document_service
from app.services.ai_queue import AiJobClaim
from app.services.blobstore import BlobNotFound, FsBlobStore
from app.services.email import drain_spawned_emails
from app.services.inbound_mail import (
    actions,
    addresses,
    filing,
    process,
    receive,
    retention,
    senders,
    storage,
)
from app.services.insurance import create_claim, create_expense
from app.services.supplement import create_supplement, log_intake
from app.services.supplement import decrypt_payload as supplement_payload
from tests.inbound_mail_fixtures import plain_trusted_forward
from tests.inbound_mail_helpers import (
    Ctx,
    add_co_member,
    auth,
    deliver,
    enable_address,
    only_item,
    patch_trust,
    register,
    trust,
    turn_on_email_in,
)
from tests.key_change_helpers import change_family_keys
from tests.lock_bounds import bounded_lock_sessions
from tests.test_inbound_foundation import consent_body
from tests.test_inbox_records import _set_flag


async def test_pg_always_accept_rejects_oversized_from_before_writes(pg_account, monkeypatch):
    client, ctx = pg_account
    await _enable(client, ctx)
    patch_trust(monkeypatch)
    raw = plain_trusted_forward(sender="x" * 330 + "@example.com")
    assert (await deliver(raw, ctx.address)).accepted == 1
    msg = await only_item(ctx.user_id)
    claim = await _claim(ctx, msg.id)
    async with db.SessionLocal() as session:
        assert await process.process_inbound_message(session, msg.id, claim=claim) == "held"
        audits_before = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.family_id == UUID(ctx.unit_id))
        )
    resp = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/accept",
        headers=auth(ctx.token),
        json={"always_trust": True},
    )
    assert resp.status_code == 422
    assert "x" * 330 not in resp.text
    async with db.SessionLocal() as session:
        after = await session.get(InboundMessage, msg.id)
        assert after.status == InboundStatus.held and after.accepted_at is None
        assert (
            await session.scalar(
                select(func.count())
                .select_from(TrustedSender)
                .where(
                    TrustedSender.user_id == ctx.user_id,
                    TrustedSender.origin == TrustedSenderOrigin.accepted,
                )
            )
            == 0
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.family_id == UUID(ctx.unit_id))
            )
            # Reading the sender opened the key; the refusal keeps only that in the log.
            == audits_before + 1
        )


async def _parser_document(ctx):
    async with db.SessionLocal() as session:
        [doc] = await document_service.store_documents(
            session,
            family_id=UUID(ctx.unit_id),
            member_id=UUID(ctx.self_id),
            files=[
                document_service.UploadedFile("synthetic.txt", "text/plain", b"Haemoglobin 135 g/L")
            ],
            document_type=DocumentType.lab_report,
            document_date=None,
            exclude_from_processing=False,
            principal=Principal.worker("synthetic parser"),
            # Synthetic bytes, never uploaded: nothing to scan, and the parser needs a servable row.
            scan_status=ScanStatus.not_scanned,
        )
        await session.commit()
        return doc.id


async def _verify_parser_ciphertext(ctx, document_id):
    async with db.SessionLocal() as session:
        doc = await session.scalar(
            select(Document)
            .where(Document.id == document_id)
            .options(
                undefer(Document.text_ciphertext),
                undefer(Document.extraction_metadata_ciphertext),
                undefer(Document.llm_candidates_ciphertext),
            )
        )
        async with open_family_cipher(
            session,
            UUID(ctx.unit_id),
            Principal.worker("synthetic verification"),
            reason="verify parser persistence",
        ) as cipher:
            assert (
                cipher.decrypt_str(doc.text_ciphertext, context=doc.aad_context("text_ciphertext"))
                == "Haemoglobin 135 g/L"
            )
            assert cipher.decrypt_str(
                doc.extraction_metadata_ciphertext,
                context=doc.aad_context("extraction_metadata_ciphertext"),
            )
            payload = document_service.load_llm_candidates(
                doc.llm_candidates_ciphertext, cipher, doc.aad_context("llm_candidates_ciphertext")
            )
            from parser_runner.algorithms import candidate_operation

            labs = candidate_operation("", payload, mode="review").labs
            assert len(labs) == 1 and labs[0].value == 135


def _enable_second_reader(monkeypatch):
    from app.services.extract import LabCandidate

    monkeypatch.setattr(extract_llm, "llm_second_read_enabled", lambda: True)

    async def read(text, *, family_id, wait):
        return [], [
            LabCandidate("haemoglobin", "Haemoglobin", 135, "g/L", context="Haemoglobin 135 g/L")
        ]

    monkeypatch.setattr(extract_llm, "second_read", read)


@pytest.mark.parametrize("phase", ["before persistence", "after persistence"])
async def test_pg_parser_holds_crypto_lock_until_commit(pg_account, pg_race, monkeypatch, phase):
    _, ctx = pg_account
    doc_id = await _parser_document(ctx)
    _enable_second_reader(monkeypatch)
    opened, release = asyncio.Event(), asyncio.Event()
    pids = {}
    original = document_service.open_family_cipher

    @asynccontextmanager
    async def pause_persistence(session, *args, **kwargs):
        async with original(session, *args, **kwargs) as cipher:
            if kwargs.get("reason") == "store extracted text" and phase == "before persistence":
                pids["parser"] = await _pid(session)
                opened.set()
                await release.wait()
            yield cipher
            if kwargs.get("reason") == "store extracted text" and phase == "after persistence":
                pids["parser"] = await _pid(session)
                opened.set()
                await release.wait()

    monkeypatch.setattr(document_service, "open_family_cipher", pause_persistence)
    original_rotation_lock = rotation.acquire_family_crypto_lock

    async def observe_rotation_lock(session, *args, **kwargs):
        pids["rotation"] = await _pid(session)
        return await original_rotation_lock(session, *args, **kwargs)

    monkeypatch.setattr(rotation, "acquire_family_crypto_lock", observe_rotation_lock)

    async def parse():
        async with db.SessionLocal() as session:
            result = await document_service.parse_document(
                session, doc_id, Principal.worker("synthetic parser")
            )
            assert result == ParseStatus.parsed
            await session.commit()

    async def rotate():
        await opened.wait()
        async with db.SessionLocal() as session:
            await change_family_keys(
                session, UUID(ctx.unit_id), Principal.worker("synthetic rotation")
            )
            await session.commit()
            await rotation.purge_rotation_blobs(session)

    async def witness():
        await opened.wait()
        while "rotation" not in pids:
            await asyncio.sleep(0)
        await pg_race.assert_blocked(pids["rotation"], pids["parser"])
        release.set()

    try:
        await pg_race.run(parse, rotate, witness)
    finally:
        release.set()
    await _verify_parser_ciphertext(ctx, doc_id)


@pytest.mark.pg_race
@pytest.mark.security_foundation
async def test_pg_parser_refreshes_key_after_rotation_during_extraction(pg_account, monkeypatch):
    _, ctx = pg_account
    doc_id = await _parser_document(ctx)
    _enable_second_reader(monkeypatch)
    extracted, release = asyncio.Event(), asyncio.Event()
    original = document_service.parse_document_isolated

    async def pause_extraction(*args, **kwargs):
        result = await original(*args, **kwargs)
        extracted.set()
        await release.wait()
        return result

    monkeypatch.setattr(document_service, "parse_document_isolated", pause_extraction)

    async def parse():
        async with db.SessionLocal() as session:
            cached = await session.scalar(
                select(FamilyKey).where(FamilyKey.family_id == UUID(ctx.unit_id))
            )
            assert cached.key_version == 1
            assert (
                await document_service.parse_document(
                    session, doc_id, Principal.worker("synthetic parser")
                )
                == ParseStatus.parsed
            )
            await session.commit()

    async with _tasks(parse()) as tasks:
        try:
            await asyncio.wait_for(extracted.wait(), WAIT_S)
            async with db.SessionLocal() as session:
                await change_family_keys(
                    session, UUID(ctx.unit_id), Principal.worker("synthetic rotation")
                )
                await session.commit()
                await rotation.purge_rotation_blobs(session)
        finally:
            release.set()
        await asyncio.wait_for(tasks[0], WAIT_S)
    await _verify_parser_ciphertext(ctx, doc_id)


async def test_pg_inline_reparse_waits_for_rotation_before_document_update(pg_account, monkeypatch):
    """A waiting reparse must leave rotation free to update the existing document."""
    from app.api import documents as document_api

    client, ctx = pg_account
    doc_id = await _parser_document(ctx)
    _enable_second_reader(monkeypatch)
    async with db.SessionLocal() as session:
        assert (
            await document_service.parse_document(
                session, doc_id, Principal.worker("synthetic parser")
            )
            == ParseStatus.parsed
        )
        await session.commit()
    held, attempted, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pids, updates = {}, []
    original = document_service.acquire_family_crypto_lock
    original_api_lock = document_api.lock_source_egress_families

    async def hold_rotation_lock(session, *args, **kwargs):
        result = await original(session, *args, **kwargs)
        assert result
        pids["rotation"] = await _pid(session)
        held.set()
        await release.wait()
        return result

    async def observe_reparse_lock(session, *args, **kwargs):
        pids["reparse"] = await _pid(session)
        attempted.set()
        return await original(session, *args, **kwargs)

    async def observe_reparse_api_lock(session, **kwargs):
        pids["reparse"] = await _pid(session)
        attempted.set()
        return await original_api_lock(session, **kwargs)

    def observe_update(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("UPDATE DOCUMENTS "):
            updates.append("document update")

    monkeypatch.setattr(rotation, "acquire_family_crypto_lock", hold_rotation_lock)
    monkeypatch.setattr(document_api, "lock_source_egress_families", observe_reparse_api_lock)
    monkeypatch.setattr(document_service, "acquire_family_crypto_lock", observe_reparse_lock)

    async def rotate():
        async with db.SessionLocal() as session:
            await change_family_keys(
                session, UUID(ctx.unit_id), Principal.worker("synthetic rotation")
            )
            await session.commit()
            await rotation.purge_rotation_blobs(session)

    async def reparse():
        await held.wait()
        return await client.post(
            f"/families/{ctx.unit_id}/documents/{doc_id}/reparse", headers=auth(ctx.token)
        )

    engine = db.SessionLocal.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", observe_update)
    try:
        async with _tasks(rotate(), reparse()) as tasks:
            try:
                await asyncio.wait_for(attempted.wait(), WAIT_S)
                await _blocked(tasks, pids["reparse"], pids["rotation"])
                assert updates == [], "reparse updated the document before its crypto lock"
            finally:
                release.set()
            _, response = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    finally:
        event.remove(engine, "before_cursor_execute", observe_update)
    # The keys changed while the request waited: the device fetches the new ones and sends it again.
    assert response.status_code == 428, response.text
    assert response.json()["detail"]["code"] == "vault_key_epoch_mismatch"
    response = await client.post(
        f"/families/{ctx.unit_id}/documents/{doc_id}/reparse", headers=auth(ctx.token)
    )
    assert response.status_code == 200, response.text
    # A reparse only marks the document pending and enqueues the job (it never parses in the
    # request); the worker parses after commit, so run that step here under the new key.
    assert response.json()["parse_status"] == "pending"
    assert updates  # Both the real rotation and the reparse's queued-state write persisted.
    async with db.SessionLocal() as session:
        assert (
            await document_service.parse_document(
                session, doc_id, Principal.worker("synthetic parser")
            )
            == ParseStatus.parsed
        )
        await session.commit()
    await _verify_parser_ciphertext(ctx, doc_id)
    async with db.SessionLocal() as session:
        key = await session.scalar(
            select(FamilyKey).where(FamilyKey.family_id == UUID(ctx.unit_id))
        )
        assert key.key_version == 2


@pytest.mark.parametrize("private", [False, True])
async def test_pg_keyed_upload_waits_for_account_close_before_user_fk(
    pg_account, monkeypatch, private, *, mail
):
    """Hold no user FK lock while waiting; refuse the closed login before storing anything."""
    from app.api import documents as document_api

    # The `mail` fixture already captures every send silently. Don't replace it: the invited
    # co-member's inbox-proof code has to be read back from that capture.
    # Isolate the committed access cut from the later login sweep (inline under pg_client).
    # C1 rechecks the now-revoked session after the family lock, before a receipt or store.
    monkeypatch.setattr("app.tasks.InlineDispatcher.wake_erasure", AsyncMock())

    client, ctx = pg_account
    await add_co_member(
        client, ctx.token, ctx.unit_id, f"co-keyed-upload-{uuid4()}@example.com", "owner", mail=mail
    )
    await _enable(client, ctx)
    held, attempted, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pids, inserts = {}, []
    original = document_api.lock_source_egress_families
    original_close_lock = retention.acquire_family_crypto_lock
    user_locked = asyncio.Event()
    original_user_lock = addresses._lock_user

    async def hold_close_lock(session, *args, **kwargs):
        result = await original_close_lock(session, *args, **kwargs)
        if not held.is_set():
            pids["close"] = await _pid(session)
            held.set()
            await release.wait()
        return result

    async def observe_upload_lock(session, *args, **kwargs):
        pids["upload"] = await _pid(session)
        attempted.set()
        return await original(session, *args, **kwargs)

    async def observe_user_lock(session, user_id):
        await original_user_lock(session, user_id)
        user_locked.set()

    def observe_insert(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO IDEMPOTENCY_KEYS "):
            inserts.append("idempotency insert")

    monkeypatch.setattr(retention, "acquire_family_crypto_lock", hold_close_lock)
    monkeypatch.setattr(document_api, "lock_source_egress_families", observe_upload_lock)
    monkeypatch.setattr(addresses, "_lock_user", observe_user_lock)
    key = str(uuid4())

    async def close():
        return await client.post(
            "/auth/close-account",
            json={"confirm": True, "password": "correct horse battery staple"},
            headers=auth(ctx.token),
        )

    async def upload():
        await held.wait()
        return await client.post(
            f"/families/{ctx.unit_id}/documents",
            files={"file": ("synthetic.txt", b"Haemoglobin 135 g/L", "text/plain")},
            data={"member_id": ctx.self_id, "exclude_from_processing": str(private).lower()},
            headers={**auth(ctx.token), "Idempotency-Key": key},
        )

    engine = db.SessionLocal.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", observe_insert)
    try:
        async with _tasks(close(), upload()) as tasks:
            try:
                await asyncio.wait_for(attempted.wait(), WAIT_S)
                await _blocked(tasks, pids["upload"], pids["close"])
                assert inserts == [], "upload pinned the user FK before acquiring the family lock"
            finally:
                release.set()
            closed, uploaded = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    finally:
        event.remove(engine, "before_cursor_execute", observe_insert)
    assert user_locked.is_set()  # The real close completed its conflicting FOR UPDATE.
    assert closed.status_code == 202 and closed.json()["families_erased"] == 0
    assert uploaded.status_code == 401, uploaded.text
    assert uploaded.json() == {
        "detail": {"code": "revoked", "message": "session expired, please sign in again"}
    }
    assert inserts == []
    async with db.SessionLocal() as session:
        assert not (await session.get(User, ctx.user_id)).is_active
        receipt = await session.scalar(
            select(IdempotencyKey).where(
                IdempotencyKey.user_id == ctx.user_id, IdempotencyKey.key == key
            )
        )
        assert receipt is None
        for model in (Document, DocumentCollection, AiJob):
            assert not await session.scalar(
                select(func.count()).select_from(model).where(model.family_id == UUID(ctx.unit_id))
            )
        assert not await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.family_id == UUID(ctx.unit_id),
                AuditLog.action.in_([AuditAction.document_create, AuditAction.document_parse]),
            )
        )


pytestmark = pytest.mark.pg

SENDER = "sender@example.invalid"
WAIT_S = 20


@pytest_asyncio.fixture
async def pg_account(pg_client, monkeypatch):
    await turn_on_email_in(monkeypatch)
    token, family_id, member_id, user_id = await register(
        pg_client, f"inbound-pg-{uuid4()}@example.com"
    )
    ctx = Ctx(token, family_id, member_id, user_id, "")
    yield pg_client, ctx
    await drain_spawned_emails(timeout=5)
    async with db.SessionLocal() as session:
        await session.execute(delete(AiJob).where(AiJob.family_id == UUID(ctx.unit_id)))
        await session.commit()


async def _enable(client, ctx):
    ctx.address = await enable_address(client, ctx.token)


async def _pid(session):
    return await session.scalar(text("SELECT pg_backend_pid()"))


@asynccontextmanager
async def _tasks(*operations):
    tasks = [asyncio.create_task(operation) for operation in operations]
    try:
        yield tasks
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _blocked(tasks, waiter, holder, *, advanced=None):
    """Wait for evidence from PostgreSQL, not a scheduling delay or a mock lock."""
    waiters = waiter if isinstance(waiter, list) else [waiter]
    assert holder not in waiters, "the racers must use independent connections"
    async with asyncio.timeout(WAIT_S), db.SessionLocal() as observer:
        while True:
            blocked = await observer.scalar(
                text(
                    "SELECT pid FROM pg_stat_activity "
                    "WHERE pid = ANY(CAST(:waiters AS integer[])) "
                    "AND :holder = ANY(pg_blocking_pids(pid)) LIMIT 1"
                ),
                {"holder": holder, "waiters": waiters},
            )
            if blocked:
                assert all(not task.done() for task in tasks)
                return
            if advanced is not None and advanced.is_set():
                pytest.fail("filing passed its FOR UPDATE while another transaction held the item")
            for task in tasks:
                if task.done():
                    task.result()  # Surface unexpected production exceptions first.
                    pytest.fail("a racing operation finished without PostgreSQL lock exclusion")


@asynccontextmanager
async def _gate_lock(monkeypatch, module, name):
    """Start both calls together and hold the first REAL lock until it has a waiter."""
    barrier = asyncio.Barrier(2)
    held, release = asyncio.Event(), asyncio.Event()
    state = {"pids": []}
    original = getattr(module, name)

    async def gated(session, *args, **kwargs):
        pid = await _pid(session)
        if pid in state["pids"]:
            return await original(session, *args, **kwargs)
        state["pids"].append(pid)
        await barrier.wait()
        result = await original(session, *args, **kwargs)
        if not held.is_set():
            state["holder"] = pid
            held.set()
            await release.wait()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(module, name, gated)
        try:
            yield state, held, release
        finally:
            release.set()


async def _gate_blocked(tasks, state, held):
    await asyncio.wait_for(held.wait(), WAIT_S)
    assert len(set(state["pids"])) == 2
    waiter = next(pid for pid in state["pids"] if pid != state["holder"])
    await _blocked(tasks, waiter, state["holder"])


async def _claim(ctx, message_id):
    """Claim only this test's job; the pg lane uses additive, per-test data."""
    async with db.SessionLocal() as session:
        job = await session.scalar(
            select(AiJob)
            .where(
                AiJob.family_id == UUID(ctx.unit_id),
                AiJob.kind == "inbound_mail",
                AiJob.payload["message_id"].as_string() == str(message_id),
            )
            .with_for_update()
        )
        assert job is not None
        job.status = "running"
        job.attempts += 1
        job.started_at = datetime.now(UTC)
        claim = AiJobClaim(job.id, job.attempts)
        await session.commit()
        return claim


async def _read_raw(ctx, raw):
    async with db.SessionLocal() as session:
        msg = await session.scalar(
            select(InboundMessage).where(InboundMessage.owner_user_id == ctx.user_id)
        )
        assert msg is not None
        decoded = await storage.decrypt_raw(session, msg, reason="synthetic pg verification")
        matches = decoded == raw
        assert matches, "the stored raw email must decrypt without modification"
        key = await session.scalar(
            select(FamilyKey).where(FamilyKey.family_id == UUID(ctx.unit_id))
        )
        assert key.key_version == 2


async def test_pg_receipt_waits_for_rotation_and_refreshes_cached_dek(pg_account):
    """Removing receipt's crypto lock or cached-key refresh breaks decryption."""
    client, ctx = pg_account
    await _enable(client, ctx)
    raw = plain_trusted_forward(sender=SENDER)
    barrier = asyncio.Barrier(2)
    rotated, receiving, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pids = {}

    async def rotate():
        async with db.SessionLocal() as session:
            pids["rotation"] = await _pid(session)
            await barrier.wait()
            await change_family_keys(
                session, UUID(ctx.unit_id), Principal.worker("synthetic pg rotation")
            )
            rotated.set()
            await release.wait()
            await session.commit()
            await rotation.purge_rotation_blobs(session)

    async def receipt():
        async with db.SessionLocal() as session:
            pids["receipt"] = await _pid(session)
            # Retain a strong reference so the identity map really holds the OLD key.
            cached = await session.scalar(
                select(FamilyKey).where(FamilyKey.family_id == UUID(ctx.unit_id))
            )
            assert cached.key_version == 1
            await barrier.wait()
            await rotated.wait()
            receiving.set()
            result = await receive.receive_message(
                session, None, raw, [ctx.address], InboundVia.cli
            )
            return result

    async with _tasks(rotate(), receipt()) as tasks:
        try:
            await asyncio.wait_for(receiving.wait(), WAIT_S)
            await _blocked(tasks, pids["receipt"], pids["rotation"])
        finally:
            release.set()
        _, result = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert (result.accepted, result.duplicates, result.dropped) == (1, 0, 0)
    await _read_raw(ctx, raw)


async def test_pg_rotation_waits_until_receipt_commits_then_reencrypts(
    pg_account, pg_race, monkeypatch
):
    """Releasing receipt's lock before commit strands ciphertext under the old DEK."""
    client, ctx = pg_account
    await _enable(client, ctx)
    raw = plain_trusted_forward(sender=SENDER)
    encrypted, release = asyncio.Event(), asyncio.Event()
    original = receive.put_raw

    async def pause_after_encrypt(session, msg, ciphertext):
        await original(session, msg, ciphertext)
        encrypted.set()
        await release.wait()

    monkeypatch.setattr(receive, "put_raw", pause_after_encrypt)
    pids = {}
    original_lock = receive.acquire_family_crypto_lock

    async def observe_receipt_lock(session, *args, **kwargs):
        pids["receipt"] = await _pid(session)
        return await original_lock(session, *args, **kwargs)

    monkeypatch.setattr(receive, "acquire_family_crypto_lock", observe_receipt_lock)
    original_rotation_lock = rotation.acquire_family_crypto_lock

    async def observe_rotation_lock(session, *args, **kwargs):
        pids["rotation"] = await _pid(session)
        return await original_rotation_lock(session, *args, **kwargs)

    monkeypatch.setattr(rotation, "acquire_family_crypto_lock", observe_rotation_lock)

    async def rotate():
        async with db.SessionLocal() as session:
            await encrypted.wait()
            await change_family_keys(
                session, UUID(ctx.unit_id), Principal.worker("synthetic pg rotation")
            )
            await session.commit()
            await rotation.purge_rotation_blobs(session)

    async def witness():
        await encrypted.wait()
        while "rotation" not in pids:
            await asyncio.sleep(0)
        await pg_race.assert_blocked(pids["rotation"], pids["receipt"])
        release.set()

    try:
        result, _, _ = await pg_race.run(lambda: deliver(raw, ctx.address), rotate, witness)
    finally:
        release.set()
    assert result.accepted == 1
    await _read_raw(ctx, raw)


async def test_pg_concurrent_receipts_cannot_exceed_family_pending_cap(pg_account, monkeypatch):
    """An unlocked count/insert lets two different messages consume the last slot."""
    client, ctx = pg_account
    await _enable(client, ctx)
    monkeypatch.setattr(receive, "PENDING_CAP_PER_FAMILY", 1)
    async with _gate_lock(monkeypatch, receive, "acquire_family_crypto_lock") as gate:
        state, held, release = gate
        async with _tasks(
            deliver(plain_trusted_forward(sender=SENDER), ctx.address),
            deliver(plain_trusted_forward(sender=SENDER), ctx.address),
        ) as tasks:
            try:
                await _gate_blocked(tasks, state, held)
            finally:
                release.set()
            results = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert sorted((r.accepted, r.duplicates, r.dropped) for r in results) == [(0, 0, 1), (1, 0, 0)]
    async with db.SessionLocal() as session:
        pending = await session.scalar(
            select(func.count())
            .select_from(InboundMessage)
            .where(
                InboundMessage.family_id == UUID(ctx.unit_id),
                InboundMessage.status.in_(OPEN_STATUSES),
            )
        )
        jobs = await session.scalar(
            select(func.count()).select_from(AiJob).where(AiJob.family_id == UUID(ctx.unit_id))
        )
    assert pending == 1
    assert jobs == 1


@pytest.mark.pg_race
async def test_pg_concurrent_first_enable_returns_one_address_to_both_callers(
    pg_account, pg_race, monkeypatch
):
    """Two first enables must serialize before minting, without a unique-constraint 500."""
    client, ctx = pg_account
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(InboundAddress)
                .where(InboundAddress.user_id == ctx.user_id)
            )
            == 0
        )
    from app.api import inbound_address as address_api

    seed = AsyncMock(wraps=address_api.seed_login_email)
    monkeypatch.setattr(address_api, "seed_login_email", seed)
    body = await consent_body(client, ctx.token)
    async with _gate_lock(monkeypatch, addresses, "acquire_family_crypto_lock") as gate:
        state, held, release = gate
        async with _tasks(
            *(
                client.post(
                    "/me/inbound-address",
                    json=body,
                    headers=auth(ctx.token),
                )
                for _ in range(2)
            )
        ) as tasks:
            try:
                await _gate_blocked(tasks, state, held)
            finally:
                release.set()
            responses = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert [r.status_code for r in responses] == [200, 200]
    assert seed.await_count == 1
    assert all(r.json()["enabled"] for r in responses)
    same_address = responses[0].json()["address"] == responses[1].json()["address"]
    assert same_address, "both callers must get the same forwarding address"
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(InboundAddress).where(InboundAddress.user_id == ctx.user_id)
            )
        )
        assert len(rows) == 1 and rows[0].enabled
        matches = await addresses.address_string(rows[0]) == responses[0].json()["address"]
        assert matches, "the response must name the one enabled address"


@pytest.mark.parametrize("origins", [("own", "own"), ("accepted", "accepted"), ("own", "accepted")])
async def test_pg_concurrent_sender_adds_cannot_exceed_twenty(pg_account, monkeypatch, origins):
    """Removing either sender-add's user row lock lets both callers use slot 20."""
    client, ctx = pg_account
    from app.schemas.inbound_mail import InboundProcessorConsent

    consent = InboundProcessorConsent(
        **(await consent_body(client, ctx.token))["processor_consent"]
    )
    async with db.SessionLocal() as session:
        await addresses.enable_address(
            session,
            user=await session.get(User, ctx.user_id),
            principal=Principal.user(str(ctx.user_id)),
            processor_consent=consent,
        )
        session.add_all(
            TrustedSender(
                user_id=ctx.user_id,
                address=f"seed-{n}@example.invalid",
                origin=TrustedSenderOrigin.accepted,
                confirmed_at=datetime.now(UTC),
            )
            for n in range(19)
        )
        await session.commit()
    barrier = asyncio.Barrier(2)
    counted, release = asyncio.Event(), asyncio.Event()
    pids = {}
    holder = {}
    original = senders._count

    async def pause_last_slot(session, user_id):
        count = await original(session, user_id)
        pid = await _pid(session)
        if not counted.is_set():
            assert count == 19
            holder["pid"] = pid
            counted.set()
            await release.wait()
        return count

    monkeypatch.setattr(senders, "_count", pause_last_slot)

    async def add(n, origin):
        async with db.SessionLocal() as session:
            pids[n] = await _pid(session)
            user = await session.get(User, ctx.user_id)
            await barrier.wait()
            try:
                if origin == "own":
                    await senders.add_own_sender(
                        session,
                        None,
                        user=user,
                        address=f"new-{n}@example.com",
                        principal=Principal.user(str(ctx.user_id)),
                    )
                else:
                    await senders.add_accepted_sender(
                        session,
                        user_id=ctx.user_id,
                        address=f"new-{n}@example.com",
                        principal=Principal.user(str(ctx.user_id)),
                    )
            except senders.SenderLimit:
                await session.rollback()
                return "limit"
            await session.commit()
            return "added"

    async with _tasks(*(add(n, origin) for n, origin in enumerate(origins))) as tasks:
        try:
            await asyncio.wait_for(counted.wait(), WAIT_S)
            waiter = next(pid for pid in pids.values() if pid != holder["pid"])
            await _blocked(tasks, waiter, holder["pid"])
        finally:
            release.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert sorted(results) == ["added", "limit"]
    async with db.SessionLocal() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(TrustedSender)
            .where(TrustedSender.user_id == ctx.user_id)
        )
    assert count == 20


async def test_pg_discard_during_processing_fences_summary_and_bell(pg_account, monkeypatch):
    """A finalizer using stale ORM status resurrects a concurrently discarded item."""
    client, ctx = pg_account
    await _enable(client, ctx)
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    assert (await deliver(plain_trusted_forward(sender=SENDER), ctx.address)).accepted == 1
    msg = await only_item(ctx.user_id)
    claim = await _claim(ctx, msg.id)
    paused, resume, discarded, commit_discard = (asyncio.Event() for _ in range(4))
    finalizing = asyncio.Event()
    pids = {}
    original = process.acquire_family_crypto_lock

    async def pause_inference(*args):
        paused.set()
        await resume.wait()
        return []

    async def observe_final_lock(session, *args, **kwargs):
        if resume.is_set():
            pids["worker"] = await _pid(session)
            finalizing.set()
        return await original(session, *args, **kwargs)

    monkeypatch.setattr(process, "extract_free_text", pause_inference)
    monkeypatch.setattr(process, "acquire_family_crypto_lock", observe_final_lock)

    async def worker():
        async with db.SessionLocal() as session:
            return await process.process_inbound_message(session, msg.id, claim=claim)

    async def discard():
        await paused.wait()
        async with db.SessionLocal() as session:
            await actions.discard_item(
                session,
                family_id=UUID(ctx.unit_id),
                user_id=ctx.user_id,
                item_id=msg.id,
                principal=Principal.user(str(ctx.user_id)),
            )
            await session.commit()
            # Hold only the item row in a new transaction. The worker can take its
            # family/job locks, then must wait at the actual FOR UPDATE fence.
            await session.scalar(
                select(InboundMessage).where(InboundMessage.id == msg.id).with_for_update()
            )
            pids["discard"] = await _pid(session)
            discarded.set()
            await commit_discard.wait()
            await session.commit()

    async with _tasks(worker(), discard()) as tasks:
        try:
            await asyncio.wait_for(discarded.wait(), WAIT_S)
            resume.set()
            await asyncio.wait_for(finalizing.wait(), WAIT_S)
            await _blocked(tasks, pids["worker"], pids["discard"])
        finally:
            resume.set()
            commit_discard.set()
        result, _ = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert result == "superseded"
    async with db.SessionLocal() as session:
        row = (
            await session.execute(
                select(
                    InboundMessage.status,
                    InboundMessage.raw_ciphertext,
                    InboundMessage.summary_ciphertext,
                    InboundMessage.raw_storage_ref,
                    InboundMessage.terminal_at,
                ).where(InboundMessage.id == msg.id)
            )
        ).one()
        assert row.status == InboundStatus.discarded
        assert row.raw_ciphertext is None and row.summary_ciphertext is None
        assert row.raw_storage_ref is None and row.terminal_at is not None
        assert (
            await session.scalar(
                select(func.count())
                .select_from(Notification)
                .where(
                    Notification.source_record_id == msg.id,
                    Notification.kind.in_(("inbox", "inbox_held")),
                )
            )
            == 0
        )


async def test_pg_concurrent_filing_creates_one_collection_and_purges_raw_once(
    pg_account, monkeypatch, tmp_path
):
    """Unlocked filing duplicates documents; pre-commit/double purge breaks raw storage."""
    client, ctx = pg_account
    await _enable(client, ctx)
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    monkeypatch.setattr(storage, "blob_store_for", lambda backend: store)
    monkeypatch.setattr(blob_mutation, "blob_store_for", lambda backend: store)
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    assert (await deliver(plain_trusted_forward(sender=SENDER), ctx.address)).accepted == 1
    msg = await only_item(ctx.user_id)
    raw_ref = msg.raw_storage_ref
    assert raw_ref is not None
    claim = await _claim(ctx, msg.id)
    async with db.SessionLocal() as session:
        assert await process.process_inbound_message(session, msg.id, claim=claim) == "ready"
    barrier = asyncio.Barrier(2)
    started, locked, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    state = {"pids": []}
    original_owned, original_delete = filing.owned_item, store.delete
    original_access = filing.require_locked_family_access
    deletions = []

    async def gated_access(family_id, current, session):
        pid = await _pid(session)
        if pid not in state["pids"] and len(state["pids"]) < 2:
            state["pids"].append(pid)
            if len(state["pids"]) == 2:
                started.set()
            await barrier.wait()
        return await original_access(family_id, current, session)

    async def gated_owned(session, **kwargs):
        item = await original_owned(session, **kwargs)
        if not locked.is_set():
            state["holder"] = await _pid(session)
            locked.set()
            await release.wait()
        return item

    async def checked_delete(ref):
        # A new connection must see the purge before physical deletion.
        async with db.SessionLocal() as session:
            row = (
                await session.execute(
                    select(
                        InboundMessage.status,
                        InboundMessage.raw_ciphertext,
                        InboundMessage.raw_storage_ref,
                    ).where(InboundMessage.id == msg.id)
                )
            ).one()
            assert row.status == InboundStatus.filed
            assert row.raw_ciphertext is None and row.raw_storage_ref is None
        deletions.append(ref)
        await original_delete(ref)

    monkeypatch.setattr(filing, "require_locked_family_access", gated_access)
    monkeypatch.setattr(filing, "owned_item", gated_owned)
    monkeypatch.setattr(store, "delete", checked_delete)
    async with db.SessionLocal() as row_holder:
        await row_holder.scalar(
            select(InboundMessage).where(InboundMessage.id == msg.id).with_for_update()
        )
        holder_pid = await _pid(row_holder)
        async with _tasks(
            *(
                client.post(
                    f"/families/{ctx.unit_id}/inbox/{msg.id}/file",
                    headers=auth(ctx.token),
                    json={"member_id": ctx.self_id, "private": True},
                )
                for _ in range(2)
            )
        ) as tasks:
            try:
                await asyncio.wait_for(started.wait(), WAIT_S)
                # One file call waits on the item row; the other waits on that
                # call's family lock. Releasing the row lets the first file proceed.
                await _blocked(tasks, state["pids"], holder_pid, advanced=locked)
                await row_holder.rollback()
                await _gate_blocked(tasks, state, locked)
            finally:
                await row_holder.rollback()
                release.set()
            responses = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert sorted(r.status_code for r in responses) == [200, 409]
    result = next(r.json() for r in responses if r.status_code == 200)
    assert deletions == []  # the worker's job, once the purge has committed
    await blob_mutation.run_due_blob_deletes()
    assert deletions.count(raw_ref) == 1
    with pytest.raises(BlobNotFound):
        await store.get(raw_ref)
    async with db.SessionLocal() as session:
        collections = list(
            await session.scalars(
                select(DocumentCollection).where(DocumentCollection.family_id == UUID(ctx.unit_id))
            )
        )
        documents = list(
            await session.scalars(select(Document).where(Document.family_id == UUID(ctx.unit_id)))
        )
        assert collections == [] and result["collection_id"] is None
        assert len(documents) == 1 and documents[0].document_type == DocumentType.email
        assert documents[0].collection_id is None
        assert result["document_ids"] == [str(documents[0].id)]
        assert (
            await session.scalar(select(InboundMessage.status).where(InboundMessage.id == msg.id))
            == InboundStatus.filed
        )
        assert (
            await session.scalar(
                select(InboundMessage.summary_ciphertext).where(InboundMessage.id == msg.id)
            )
            is None
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.family_id == UUID(ctx.unit_id),
                    AuditLog.action == AuditAction.inbound_filed,
                    AuditLog.resource == str(msg.id),
                )
            )
            == 1
        )


@pytest.mark.pg_race
@pytest.mark.parametrize("actions_pair", [("enable", "disable"), ("rotate", "rotate")])
async def test_pg_consent_serialized_setup_replay(pg_account, pg_race, monkeypatch, actions_pair):
    client, ctx = pg_account
    await _enable(client, ctx)
    state = (await client.get("/me/inbound-address", headers=auth(ctx.token))).json()
    bodies = [await consent_body(client, ctx.token, action) for action in actions_pair]
    async with _gate_lock(monkeypatch, addresses, "acquire_family_crypto_lock") as gate:
        observed, held, release = gate
        async with _tasks(
            *(
                client.post("/me/inbound-address", json=body, headers=auth(ctx.token))
                for body in bodies
            )
        ) as tasks:
            try:
                await asyncio.wait_for(held.wait(), WAIT_S)
                waiter = next(pid for pid in observed["pids"] if pid != observed["holder"])
                await pg_race.assert_blocked(waiter, observed["holder"])
            finally:
                release.set()
            responses = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert all(r.status_code == 200 for r in responses)
    async with db.SessionLocal() as session:
        rows = (
            await session.scalars(
                select(InboundAddress).where(InboundAddress.user_id == ctx.user_id)
            )
        ).all()
        assert sum(r.enabled for r in rows) <= 1
        assert all(r.processor_consented_at is not None for r in rows)
        if actions_pair == ("rotate", "rotate"):
            assert len(rows) == 2 and sum(r.enabled for r in rows) == 1
            assert responses[0].json()["address_id"] == responses[1].json()["address_id"]
            assert responses[0].json()["address_id"] != state["address_id"]


@pytest.mark.pg_race
@pytest.mark.parametrize("phase", ["before_raw", "structural", "finish"])
@pytest.mark.parametrize("revocation", ["receipt", "role", "discard"])
async def test_pg_consent_worker_rechecks_after_release(
    pg_account, pg_race, monkeypatch, phase, revocation
):
    from app.models.family import Membership, Role
    from app.security.locks import acquire_family_crypto_lock
    from app.services.ai_queue import process_next_ai_job
    from tests.inbound_mail_helpers import payload_of

    client, ctx = pg_account
    await _enable(client, ctx)
    assert (await deliver(plain_trusted_forward(), ctx.address)).accepted == 1
    msg = await only_item(ctx.user_id)
    before = await payload_of(msg.id)
    async with db.SessionLocal() as session:
        job_id = await session.scalar(
            select(AiJob.id).where(
                AiJob.family_id == UUID(ctx.unit_id),
                AiJob.kind == "inbound_mail",
                AiJob.payload["message_id"].as_string() == str(msg.id),
            )
        )
        assert job_id is not None
    paused, release = asyncio.Event(), asyncio.Event()
    if phase == "before_raw":
        original = process._claimed_item
        calls = 0

        async def claimed(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                paused.set()
                await release.wait()
            return await original(*args, **kwargs)

        monkeypatch.setattr(process, "_claimed_item", claimed)
        monkeypatch.setattr(
            process, "decrypt_raw", AsyncMock(side_effect=AssertionError("raw after revocation"))
        )
    elif phase == "structural":
        original = process.split_isolated

        async def split(*args, **kwargs):
            result = await original(*args, **kwargs)
            assert not kwargs["include_data"], "no full parse after revocation"
            paused.set()
            await release.wait()
            return result

        monkeypatch.setattr(process, "split_isolated", split)
        monkeypatch.setattr(
            process,
            "extract_free_text",
            AsyncMock(side_effect=AssertionError("AI after revocation")),
        )
    else:
        original = process._finish

        async def finish(*args, **kwargs):
            paused.set()
            await release.wait()
            return await original(*args, **kwargs)

        monkeypatch.setattr(process, "_finish", finish)

    async def worker():
        processed = await process_next_ai_job(db.SessionLocal, job_id=job_id)
        assert processed, "the target inbound job was not claimed"
        # The queue deliberately catches processing failures. Surface an early
        # return here instead of leaving revoke waiting for an unreachable event.
        if not paused.is_set():
            async with db.SessionLocal() as session:
                job = await session.get(AiJob, job_id)
                assert job is not None
                pytest.fail(
                    f"inbound worker returned before {phase}: status={job.status}, error={job.error}"
                )
        return processed

    async def revoke():
        await paused.wait()
        async with pg_race.participant("revoke") as participant:
            session = participant.session
            await acquire_family_crypto_lock(session, UUID(ctx.unit_id), blocking=True)
            if revocation == "receipt":
                (await session.get(InboundAddress, msg.address_id)).processor_consented_at = None
            elif revocation == "role":
                member = await session.scalar(
                    select(Membership).where(
                        Membership.family_id == UUID(ctx.unit_id), Membership.user_id == ctx.user_id
                    )
                )
                member.role = Role.viewer
            else:
                await actions.discard_item(
                    session,
                    family_id=UUID(ctx.unit_id),
                    user_id=ctx.user_id,
                    item_id=msg.id,
                    principal=Principal.user(str(ctx.user_id)),
                )
            await session.commit()
        release.set()

    try:
        await pg_race.run(worker, revoke)
    finally:
        release.set()
    async with db.SessionLocal() as session:
        after = await session.get(InboundMessage, msg.id)
        assert after.status == (
            InboundStatus.discarded if revocation == "discard" else InboundStatus.policy_paused
        )
        assert after.expires_at == msg.expires_at
        assert after.sender_trust == msg.sender_trust and after.is_private == msg.is_private
        assert (
            await session.scalar(
                select(func.count())
                .select_from(Notification)
                .where(Notification.source_record_id == msg.id)
            )
            == 0
        )
        job = await session.scalar(
            select(AiJob).where(AiJob.family_id == UUID(ctx.unit_id), AiJob.kind == "inbound_mail")
        )
        assert job.status == "done"
    assert await payload_of(msg.id) == ((None, None) if revocation == "discard" else before)
    assert not await process_next_ai_job(db.SessionLocal, job_id=job_id)


@pytest.mark.pg_race
@pytest.mark.parametrize("mutation", ["disable", "rotate"])
async def test_pg_consent_receive_refreshes_address_after_setup_wins(
    pg_account, pg_race, monkeypatch, mutation
):
    client, ctx = pg_account
    await _enable(client, ctx)
    body = await consent_body(client, ctx.token, mutation)
    held, release = asyncio.Event(), asyncio.Event()
    original = addresses._retire
    holder_pid = None

    async def retire(session, row):
        nonlocal holder_pid
        await original(session, row)
        holder_pid = await _pid(session)
        held.set()
        await release.wait()

    monkeypatch.setattr(addresses, "_retire", retire)
    monkeypatch.setattr(
        receive, "put_raw", AsyncMock(side_effect=AssertionError("no store after revoke"))
    )
    waiter_pid = None

    async def ingest():
        nonlocal waiter_pid
        await held.wait()
        async with pg_race.participant("receive") as participant:
            waiter_pid = participant.pid
            return await receive.receive_message(
                participant.session, None, plain_trusted_forward(), [ctx.address], InboundVia.cli
            )

    async with _tasks(
        client.post("/me/inbound-address", json=body, headers=auth(ctx.token)), ingest()
    ) as tasks:
        try:
            await asyncio.wait_for(held.wait(), WAIT_S)
            async with asyncio.timeout(WAIT_S):
                while waiter_pid is None:
                    await asyncio.sleep(0)
            await pg_race.assert_blocked(waiter_pid, holder_pid)
        finally:
            release.set()
        response, result = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert response.status_code == 200
    assert (result.accepted, result.duplicates, result.dropped) == (0, 0, 1)


@pytest.mark.pg_race
@pytest.mark.parametrize("change", ["demotion", "erasure"])
async def test_pg_consent_owner_change_wins_before_setup(pg_account, pg_race, monkeypatch, change):
    from app.models.family import Family, Membership, Role
    from app.schemas.inbound_mail import InboundProcessorConsent
    from app.security.locks import acquire_family_crypto_lock

    client, ctx = pg_account
    consent = InboundProcessorConsent(
        **(await consent_body(client, ctx.token))["processor_consent"]
    )
    async with (
        pg_race.participant("owner-change") as holder,
        pg_race.participant("setup") as waiter,
    ):
        await acquire_family_crypto_lock(holder.session, UUID(ctx.unit_id), blocking=True)
        if change == "demotion":
            member = await holder.session.scalar(
                select(Membership).where(
                    Membership.user_id == ctx.user_id, Membership.family_id == UUID(ctx.unit_id)
                )
            )
            member.role = Role.viewer
        else:
            (await holder.session.get(Family, UUID(ctx.unit_id))).erasure_requested_at = datetime(
                2026, 10, 19, 12, tzinfo=UTC
            )
        await holder.session.flush()
        wrap = AsyncMock(side_effect=AssertionError("owner change forbids mint"))
        monkeypatch.setattr(addresses, "wrap_token", wrap)

        async def setup():
            from fastapi import HTTPException

            try:
                await addresses.enable_address(
                    waiter.session,
                    user=await waiter.session.get(User, ctx.user_id),
                    principal=Principal.user(str(ctx.user_id)),
                    processor_consent=consent,
                )
            except (HTTPException, addresses.NoWritableFamily):
                await waiter.session.rollback()
                return "refused"
            pytest.fail("setup passed revoked owner/family state")

        async def commit_change():
            await pg_race.assert_blocked(waiter.pid, holder.pid)
            await holder.session.commit()

        result, _ = await pg_race.run(setup, commit_change)
        assert result == "refused"
        wrap.assert_not_awaited()
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(InboundAddress)
                .where(InboundAddress.user_id == ctx.user_id)
            )
            == 0
        )


@pytest.mark.pg_race
@pytest.mark.security_foundation
async def test_pg_inline_parser_releases_lock_and_refuses_queued_admission(
    pg_race, pg_account, monkeypatch
):
    from app.services.parser_client import extraction_reservation
    from parser_runner.contract import ParserFailure

    _, ctx = pg_account
    doc_id = await _parser_document(ctx)
    _enable_second_reader(monkeypatch)
    arrived, release = asyncio.Event(), asyncio.Event()
    original = document_service.parse_document_isolated

    async def pause(*args, **kwargs):
        assert kwargs["family_id"] == UUID(ctx.unit_id)
        assert kwargs["reservation"].header.family_id == UUID(ctx.unit_id)
        arrived.set()
        await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(document_service, "parse_document_isolated", pause)

    async def parse():
        async with db.SessionLocal() as session:
            assert (
                await document_service.parse_document(
                    session, doc_id, Principal.worker("parser PG regression"), immediate=True
                )
                == ParseStatus.parsed
            )
            await session.commit()

    async def writer():
        async with db.SessionLocal() as session:
            await change_family_keys(
                session, UUID(ctx.unit_id), Principal.worker("parser PG rotation")
            )
            await session.commit()
            await rotation.purge_rotation_blobs(session)

    async with _tasks(parse()) as tasks:
        try:
            await asyncio.wait_for(arrived.wait(), WAIT_S)
            with pytest.raises(ParserFailure, match="parser_busy"):
                async with extraction_reservation(UUID(ctx.unit_id), wait=False):
                    pytest.fail("an existing family job must refuse immediately")
            async with _tasks(writer()) as writers:
                await asyncio.wait_for(writers[0], WAIT_S)
                assert not tasks[0].done(), "external parsing must remain paused"
                release.set()
                await asyncio.wait_for(tasks[0], WAIT_S)
        finally:
            release.set()
    await _verify_parser_ciphertext(ctx, doc_id)


@pytest.mark.parametrize("reference", ["policy", "claim"])
async def test_pg_filing_holds_a_referenced_policy_or_claim_until_commit(
    pg_account, monkeypatch, reference
):
    """Phase 3 checks a claim's policy_id / an expense's claim_id before anything is
    stored. Unlocked, a DELETE committing after that check turns the later INSERT into an FK
    violation: a 500 after the blob writes. FOR KEY SHARE makes the DELETE wait for the
    filing's commit, while an ordinary edit of the same row still goes ahead."""
    client, ctx = pg_account
    await _enable(client, ctx)
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    assert (await deliver(plain_trusted_forward(sender=SENDER), ctx.address)).accepted == 1
    msg = await only_item(ctx.user_id)
    claim = await _claim(ctx, msg.id)
    async with db.SessionLocal() as session:
        assert await process.process_inbound_message(session, msg.id, claim=claim) == "ready"
    model, field = (
        (InsurancePolicy, "policy_id") if reference == "policy" else (InsuranceClaim, "claim_id")
    )
    async with db.SessionLocal() as session:
        target = model(family_id=UUID(ctx.unit_id), payload_ciphertext=b"")
        session.add(target)
        await session.commit()
    if reference == "policy":  # a new claim on the policy; the edit renews the policy
        entries = {"claims": [{"create": {"policy_id": str(target.id)}}]}
        edit: dict[str, object] = {"renewal_date": date(2027, 1, 1)}
    else:  # a new expense on the claim; the edit pays the claim
        create = {"expense_date": "2026-10-01", "amount": 1, "claim_id": str(target.id)}
        entries = {"expenses": [{"create": create}]}
        edit = {"status": "paid"}

    async def every_kind(_session, _user, _family_id):  # baseline seeds `insurance` off
        return ["appointment", "claim", "expense", "medication"]

    checked, release, deleting = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pids = {}
    lookup = getattr(filing, f"family_{reference}")

    async def gated(session, *args, **kwargs):
        row = await lookup(session, *args, **kwargs)
        pids["filing"] = await _pid(session)
        checked.set()
        await release.wait()
        return row

    async def edit_target():
        async with db.SessionLocal() as session:
            await session.execute(text("SET LOCAL lock_timeout = '2s'"))
            await session.execute(update(model).where(model.id == target.id).values(**edit))
            await session.commit()

    async def delete_target():
        async with db.SessionLocal() as session:
            pids["delete"] = await _pid(session)
            deleting.set()
            await session.execute(delete(model).where(model.id == target.id))
            await session.commit()

    monkeypatch.setattr(filing, "record_kinds", every_kind)
    monkeypatch.setattr(filing, f"family_{reference}", gated)
    async with _tasks(
        client.post(
            f"/families/{ctx.unit_id}/inbox/{msg.id}/file",
            headers=auth(ctx.token),
            json={"member_id": ctx.self_id, "keep_email": False, **entries},
        )
    ) as tasks:
        try:
            await asyncio.wait_for(checked.wait(), WAIT_S)
            await asyncio.wait_for(edit_target(), WAIT_S)  # KEY SHARE never blocks an edit
            tasks.append(asyncio.create_task(delete_target()))
            await asyncio.wait_for(deleting.wait(), WAIT_S)
            await _blocked(tasks, pids["delete"], pids["filing"])
        finally:
            release.set()
        filed, _deleted = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert filed.status_code == 200, filed.text
    out = filed.json()
    [record_id] = out["claim_ids"] + out["expense_ids"]
    filed_model = InsuranceClaim if out["claim_ids"] else MedicalExpense
    async with db.SessionLocal() as session:
        assert await session.get(model, target.id) is None  # the DELETE ran after the commit
        record = await session.get(filed_model, UUID(record_id))
        assert record is not None and getattr(record, field) is None  # ON DELETE SET NULL


@pytest.mark.parametrize("reference", ["policy", "claim"])
async def test_pg_an_update_resending_its_reference_never_deadlocks_its_delete(
    pg_account, monkeypatch, reference
):
    """An update that re-sends its target's current policy (a claim's) or claim (an
    expense's) must take no KEY SHARE on it: taken after the target's row lock, that lock
    deadlocks with a DELETE of the policy/claim, whose ON DELETE SET NULL waits on the target.
    Two paths took it: filing's own locked lookup, and the FK check PostgreSQL runs on a row's
    SECOND UPDATE in a transaction even for an unchanged key (update_claim/update_expense now
    write the row once). Without it, the DELETE just waits for the filing's commit."""
    client, ctx = pg_account
    await _enable(client, ctx)
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    assert (await deliver(plain_trusted_forward(sender=SENDER), ctx.address)).accepted == 1
    msg = await only_item(ctx.user_id)
    claim = await _claim(ctx, msg.id)
    async with db.SessionLocal() as session:
        assert await process.process_inbound_message(session, msg.id, claim=claim) == "ready"
    family_id, principal = UUID(ctx.unit_id), Principal.user(str(ctx.user_id))
    ref: InsurancePolicy | InsuranceClaim
    target: InsuranceClaim | MedicalExpense
    async with db.SessionLocal() as session:
        if reference == "policy":  # a claim on the policy; the filing marks it paid
            ref = InsurancePolicy(family_id=family_id, payload_ciphertext=b"")
            session.add(ref)
            await session.flush()
            target = await create_claim(
                session,
                family_id=family_id,
                member_id=None,
                policy_id=ref.id,
                document_id=None,
                service_date=None,
                status="submitted",
                principal=principal,
            )
            update = {"policy_id": str(ref.id), "status": "paid"}
            entries = {"claims": [{"claim_id": str(target.id), "update": update}]}
            link, changed = "policy_id", ("status", "paid")
        else:  # an expense on the claim; the filing recategorises it
            ref = InsuranceClaim(family_id=family_id, payload_ciphertext=b"")
            session.add(ref)
            await session.flush()
            target = await create_expense(
                session,
                family_id=family_id,
                member_id=None,
                policy_id=None,
                claim_id=ref.id,
                document_id=None,
                expense_date=date(2026, 10, 1),
                category="other",
                reimbursable=False,
                principal=principal,
                amount=40,
            )
            update = {"claim_id": str(ref.id), "category": "copay"}
            entries = {"expenses": [{"expense_id": str(target.id), "update": update}]}
            link, changed = "claim_id", ("category", "copay")
        await session.commit()

    async def every_kind(_session, _user, _family_id):  # baseline seeds `insurance` off
        return ["appointment", "claim", "expense", "medication"]

    locked, release, deleting = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pids = {}
    lock_rows = filing._lock_rows

    async def gated(session, model, *args):
        rows = await lock_rows(session, model, *args)
        if model is type(target) and rows:  # the target is held until the commit
            pids["filing"] = await _pid(session)
            locked.set()
            await release.wait()
        return rows

    async def delete_reference():
        async with db.SessionLocal() as session:
            pids["delete"] = await _pid(session)
            deleting.set()
            await session.execute(delete(type(ref)).where(type(ref).id == ref.id))
            await session.commit()

    monkeypatch.setattr(filing, "record_kinds", every_kind)
    monkeypatch.setattr(filing, "_lock_rows", gated)
    async with _tasks(
        client.post(
            f"/families/{ctx.unit_id}/inbox/{msg.id}/file",
            headers=auth(ctx.token),
            json={"member_id": ctx.self_id, "keep_email": False, **entries},
        )
    ) as tasks:
        try:
            await asyncio.wait_for(locked.wait(), WAIT_S)
            tasks.append(asyncio.create_task(delete_reference()))
            await asyncio.wait_for(deleting.wait(), WAIT_S)
            # The DELETE's ON DELETE SET NULL now waits on the target the filing holds.
            await _blocked(tasks, pids["delete"], pids["filing"])
        finally:
            release.set()
        filed, _deleted = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert filed.status_code == 200, filed.text
    async with db.SessionLocal() as session:
        assert await session.get(type(ref), ref.id) is None  # the DELETE ran after the commit
        row = await session.get(type(target), target.id)
        assert row is not None and getattr(row, link) is None  # ON DELETE SET NULL
        assert getattr(row, changed[0]) == changed[1]  # the filing's change landed first


@pytest.mark.parametrize("kind", ["medication", "claim"])
async def test_pg_an_insert_referencing_a_target_the_filing_holds_never_waits(
    pg_account, monkeypatch, kind
):
    """A dose log of the medication a filing changes, or a new expense naming the claim it
    updates, INSERTs a row whose FK checks take KEY SHARE on the family AND on that target.
    Held FOR UPDATE, the target made the INSERT wait for the filing while it held KEY SHARE on
    the family row, which the filing then locks FOR UPDATE for its storage quota: a deadlock.
    The filing now holds its targets FOR NO KEY UPDATE, the lock PostgreSQL's
    own UPDATE of a non-key column takes, so the INSERT goes through and the filing waits for
    its commit instead."""
    client, ctx = pg_account
    await _enable(client, ctx)
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    assert (await deliver(plain_trusted_forward(sender=SENDER), ctx.address)).accepted == 1
    msg = await only_item(ctx.user_id)
    claim = await _claim(ctx, msg.id)
    async with db.SessionLocal() as session:
        assert await process.process_inbound_message(session, msg.id, claim=claim) == "ready"
    family_id, principal = UUID(ctx.unit_id), Principal.user(str(ctx.user_id))
    target: Supplement | InsuranceClaim
    async with db.SessionLocal() as session:
        # The hosted shape: a storage quota, which filing checks under the family row lock.
        family = await session.get(Family, family_id)
        assert family is not None
        family.storage_quota_bytes = 1 << 30
        if kind == "medication":
            med = SupplementCreate(member_id=UUID(ctx.self_id), kind="medication", name="Metformin")
            target = await create_supplement(
                session, family_id=family_id, req=med, principal=principal, today=date.today()
            )
            entries = {
                "medications": [
                    {"supplement_id": str(target.id), "update": {"dose": 1000, "dose_unit": "mg"}}
                ]
            }
        else:
            target = await create_claim(
                session,
                family_id=family_id,
                member_id=None,
                policy_id=None,
                document_id=None,
                service_date=None,
                status="submitted",
                principal=principal,
            )
            entries = {"claims": [{"claim_id": str(target.id), "update": {"status": "paid"}}]}
        await session.commit()

    async def insert(session):  # the INSERT of POST …/supplements/{id}/log or …/medical-expenses
        if kind == "medication":
            supp = await session.get(Supplement, target.id)
            await log_intake(
                session, supp=supp, taken_on=date.today(), source="manual", principal=principal
            )
        else:
            await create_expense(
                session,
                family_id=family_id,
                member_id=None,
                policy_id=None,
                claim_id=target.id,
                document_id=None,
                expense_date=date(2026, 10, 1),
                category="other",
                reimbursable=False,
                principal=principal,
                amount=40,
            )

    async def every_kind(_session, _user, _family_id):  # baseline seeds `insurance` off
        return ["appointment", "claim", "expense", "medication"]

    locked, release = asyncio.Event(), asyncio.Event()
    pids = {}
    lock_rows = filing._lock_rows

    async def gated(session, model, *args):
        rows = await lock_rows(session, model, *args)
        if model is type(target) and rows:  # the target is held until the commit
            pids["filing"] = await _pid(session)
            locked.set()
            await release.wait()
        return rows

    monkeypatch.setattr(filing, "record_kinds", every_kind)
    monkeypatch.setattr(filing, "_lock_rows", gated)
    async with _tasks(
        client.post(
            f"/families/{ctx.unit_id}/inbox/{msg.id}/file",
            headers=auth(ctx.token),
            json={"member_id": ctx.self_id, **entries},
        )
    ) as tasks:
        try:
            await asyncio.wait_for(locked.wait(), WAIT_S)
            async with db.SessionLocal() as session:
                pids["insert"] = await _pid(session)
                # Both writers now take the family crypto lock first, so the INSERT queues
                # behind the filing instead of FK-checking a row the filing holds: the old
                # row-lock cycle cannot form. It must wait, not deadlock or fail.
                writer = asyncio.create_task(insert(session))
                try:
                    await _blocked([*tasks, writer], pids["insert"], pids["filing"])
                finally:
                    release.set()
                await asyncio.wait_for(writer, WAIT_S)
                await session.commit()
        finally:
            release.set()
        [filed] = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert filed.status_code == 200, filed.text
    async with db.SessionLocal() as session:
        if kind == "medication":
            logged = (
                select(func.count())
                .select_from(SupplementIntake)
                .where(SupplementIntake.supplement_id == target.id)
            )
            assert await session.scalar(logged) == 1
            supp = await session.get(Supplement, target.id)
            async with open_family_cipher(
                session, family_id, principal, reason="synthetic pg verification"
            ) as cipher:
                assert supplement_payload(cipher, supp)["dose"] == 1000  # the filing's change
        else:
            expense = await session.scalar(
                select(MedicalExpense).where(MedicalExpense.claim_id == target.id)
            )
            assert expense is not None
            assert (await session.get(InsuranceClaim, target.id)).status == "paid"


@pytest.mark.parametrize("reference", ["policy", "claim"])
async def test_pg_filing_and_deleting_a_referenced_policy_or_claim_never_deadlock(
    pg_account, monkeypatch, reference
):
    """One filing updates a record that references the policy/claim and adds another naming it.
    It holds the first record's row, then needs KEY SHARE on the policy/claim. A DELETE holding
    that row, whose ON DELETE SET NULL waits for the first record, closed the cycle (40P01, a
    500 for one of them). The DELETE route now waits for the filing before it locks any row."""
    client, ctx = pg_account
    await _enable(client, ctx)
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    assert (await deliver(plain_trusted_forward(sender=SENDER), ctx.address)).accepted == 1
    msg = await only_item(ctx.user_id)
    claim = await _claim(ctx, msg.id)
    async with db.SessionLocal() as session:
        assert await process.process_inbound_message(session, msg.id, claim=claim) == "ready"
    await _set_flag("insurance", True)
    base, headers = f"/families/{ctx.unit_id}", auth(ctx.token)

    async def post(path, body):
        response = await client.post(f"{base}/{path}", headers=headers, json=body)
        assert response.status_code == 201, response.text
        return response.json()["id"]

    if reference == "policy":
        ref = await post("insurance-policies", {"insurer": "Acme"})
        target = await post("insurance-claims", {"policy_id": ref})
        entries = {
            "claims": [
                {"claim_id": target, "update": {"status": "paid"}},
                {"create": {"policy_id": ref}},
            ]
        }
        model, path = InsuranceClaim, f"insurance-policies/{ref}"
    else:
        ref = await post("insurance-claims", {"provider": "Clinic"})
        cost = {"expense_date": "2026-10-01", "amount": 1, "claim_id": ref}
        target = await post("medical-expenses", cost)
        entries = {
            "expenses": [
                {"expense_id": target, "update": {"category": "copay"}},
                {"create": cost},
            ]
        }
        model, path = MedicalExpense, f"insurance-claims/{ref}"

    locked, release = asyncio.Event(), asyncio.Event()
    pids = {}
    lock_rows = filing._lock_rows

    async def gated(session, row_model, *args):
        rows = await lock_rows(session, row_model, *args)
        if row_model is model and rows:
            pids["filing"] = await _pid(session)
            locked.set()
            await release.wait()
        return rows

    async def delete_waits():
        async with asyncio.timeout(WAIT_S), db.SessionLocal() as observer:
            while not await observer.scalar(
                text(
                    "SELECT count(*) FROM pg_locks "
                    "WHERE NOT granted AND :holder = ANY(pg_blocking_pids(pid))"
                ),
                {"holder": pids["filing"]},
            ):
                await asyncio.sleep(0.02)

    monkeypatch.setattr(filing, "_lock_rows", gated)
    async with _tasks(
        client.post(
            f"{base}/inbox/{msg.id}/file",
            headers=headers,
            json={"member_id": ctx.self_id, "keep_email": False, **entries},
        )
    ) as tasks:
        try:
            await asyncio.wait_for(locked.wait(), WAIT_S)
            tasks.append(asyncio.create_task(client.delete(f"{base}/{path}", headers=headers)))
            await delete_waits()
        finally:
            release.set()
        filed, deleted = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert (filed.status_code, deleted.status_code) == (200, 204), (filed.text, deleted.text)
    async with db.SessionLocal() as session:
        mine = select(model).where(model.family_id == UUID(ctx.unit_id))
        rows = (await session.scalars(mine)).all()
        assert len(rows) == 2  # both records stay, unlinked by ON DELETE SET NULL
        assert {getattr(row, f"{reference}_id") for row in rows} == {None}


@pytest.mark.parametrize("kind", ["insurance-policies", "insurance-claims", "medical-expenses"])
async def test_pg_insurance_delete_answers_busy_when_a_row_stays_locked(
    pg_account, monkeypatch, kind
):
    client, ctx = pg_account
    await _set_flag("insurance", True)
    base, headers = f"/families/{ctx.unit_id}/{kind}", auth(ctx.token)
    body = {
        "insurance-policies": {"insurer": "Acme"},
        "insurance-claims": {},
        "medical-expenses": {"expense_date": "2026-10-01", "amount": 1},
    }[kind]
    created = await client.post(base, headers=headers, json=body)
    assert created.status_code == 201, created.text
    row_url = f"{base}/{created.json()['id']}"
    model = {
        "insurance-policies": InsurancePolicy,
        "insurance-claims": InsuranceClaim,
        "medical-expenses": MedicalExpense,
    }[kind]
    async with db.SessionLocal() as holder:
        await holder.execute(
            select(model.id).where(model.family_id == UUID(ctx.unit_id)).with_for_update()
        )
        async with bounded_lock_sessions(300) as factory:
            with monkeypatch.context() as patch:
                patch.setattr(db, "SessionLocal", factory)
                refused = await asyncio.wait_for(client.delete(row_url, headers=headers), WAIT_S)
        await holder.rollback()
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == "Your family is busy. Please try again."
    assert refused.headers["retry-after"] == "1"
    assert (await client.delete(row_url, headers=headers)).status_code == 204
