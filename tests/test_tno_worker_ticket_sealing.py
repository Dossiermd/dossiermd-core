"""Worker tickets are sealed only to a key a worker holds, do not linger,
are single-use cluster-wide, and a locked family is a recorded outcome.
"""

from __future__ import annotations

import datetime
import logging
import time
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

import app.db as _appdb
from app.models.ai_job import AiJob
from app.models.family import Family
from app.models.inbound_mail import InboundAddress, InboundMessage, InboundStatus, InboundVia
from app.security import worker_ticket as wt
from app.security.grant_context import with_vault_bundle
from app.security.vault_grant import VaultKeyBundle
from app.security.worker_ticket import (
    INBOUND_STAGING_TTL_SECONDS,
    WORKER_EPOCH_TTL_SECONDS,
    WorkerEpochStore,
    WorkerEpochUnavailable,
    WorkerTicketError,
    ensure_sealing_key,
    open_vault_ticket,
    open_worker_staging_blob,
    reset_worker_tickets_for_tests,
    seal_vault_ticket,
    seal_worker_staging_blob,
    worker_vault_ticket,
)
from app.security.xwing import xwing_keygen
from app.services import ai_queue
from app.services.ai_queue import (
    KIND_EXPLAIN_RECORD,
    KIND_PARSE_DOCUMENT,
    MAX_ATTEMPTS,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    enqueue_ai_job,
    process_next_ai_job,
    requeue_stale_ai_jobs,
    scrub_stale_tickets,
)
from app.services.inbound_mail.constants import KIND_INBOUND_MAIL
from app.services.inbound_mail.process import mark_failed, process_inbound_message
from app.services.inbound_mail.receive import _store, _Target
from app.services.inbound_mail.retention import clear_stale_staging
from tests.test_tno_opaque_auth import _opaque_register_helper


def _bundle(family_id: uuid.UUID | None = None) -> VaultKeyBundle:
    return VaultKeyBundle(
        family_id=family_id or uuid.uuid4(),
        key_epoch=1,
        dk_standard=bytearray(b"\x07" * 32),
        priv_vault_seed=bytearray(b"\x08" * 32),
    )


class _FakeKhs:
    """The key service as the API sees it: only the published public worker epoch."""

    def __init__(self, epoch: tuple[str, int, bytes] | None, *, fail: bool = False) -> None:
        self.epoch, self.fail, self.calls = epoch, fail, 0

    async def fetch_worker_public_epoch(self):
        self.calls += 1
        if self.fail:
            raise HTTPException(503, "key service temporarily unavailable")
        return self.epoch


@pytest.fixture
def service_backend(monkeypatch):
    """``DM_KMS_BACKEND=service`` with a fresh, empty worker epoch store."""
    from app.config import get_settings

    reset_worker_tickets_for_tests()
    monkeypatch.setattr(get_settings(), "kms_backend", "service")
    store = WorkerEpochStore()
    monkeypatch.setattr(wt, "WORKER_EPOCH_STORE", store)
    return store


# --- Never seal to a key no worker holds ------------------------------------------


async def test_service_backend_never_seals_to_a_process_local_key(service_backend, monkeypatch):
    khs = _FakeKhs(None, fail=True)
    monkeypatch.setattr(wt, "get_khs_client", lambda: khs)

    # No published epoch at all (the startup sync failed). Before the fix this silently made up
    # a key in this process and sealed to it; the worker then dropped the job.
    with pytest.raises(WorkerEpochUnavailable):
        seal_vault_ticket(_bundle(), purpose="propagation")
    with pytest.raises(WorkerEpochUnavailable):
        seal_worker_staging_blob(family_id=uuid.uuid4(), message_id=uuid.uuid4(), data=b"mail")
    with pytest.raises(WorkerEpochUnavailable):
        await ensure_sealing_key()
    assert khs.calls == 1  # it did try the key service first
    assert service_backend._keyring == {}  # and never minted a local key


async def test_service_backend_resyncs_an_expired_epoch_before_sealing(
    service_backend, monkeypatch
):
    now = int(time.time())
    stale_kp, fresh_kp = xwing_keygen(), xwing_keygen()
    service_backend._pub_only = ("stale-epoch-kid0", now - 10, stale_kp.public_key)
    service_backend._synced_bucket = int(now // WORKER_EPOCH_TTL_SECONDS)
    khs = _FakeKhs(("fresh-epoch-kid0", now + 3600, fresh_kp.public_key))
    monkeypatch.setattr(wt, "get_khs_client", lambda: khs)

    # The cached public epoch has expired: sealing refuses rather than fall back...
    with pytest.raises(WorkerEpochUnavailable):
        seal_vault_ticket(_bundle(), purpose="propagation")
    # ...and re-syncing BEFORE sealing picks up the key a worker actually holds.
    await ensure_sealing_key()
    bundle = _bundle()
    ticket = seal_vault_ticket(bundle, purpose="propagation")

    worker = WorkerEpochStore()
    worker._keyring["fresh-epoch-kid0"] = (now + 3600, fresh_kp)
    monkeypatch.setattr(wt, "WORKER_EPOCH_STORE", worker)
    _, _, opened = open_vault_ticket(
        ticket, expected_purpose="propagation", expected_family_id=bundle.family_id
    )
    assert bytes(opened.dk_standard) == b"\x07" * 32


async def test_enqueue_fails_loudly_and_queues_nothing_without_a_worker_epoch_key(
    client, service_backend, monkeypatch
):
    monkeypatch.setattr(wt, "get_khs_client", lambda: _FakeKhs(None, fail=True))
    async with _appdb.SessionLocal() as session:
        fam = Family(name="No epoch")
        session.add(fam)
        await session.flush()
        with with_vault_bundle(_bundle(fam.id)):
            with pytest.raises(WorkerEpochUnavailable):
                await enqueue_ai_job(
                    session,
                    family_id=fam.id,
                    kind=KIND_PARSE_DOCUMENT,
                    payload={"document_id": str(uuid.uuid4())},
                )
        assert (await session.scalars(select(AiJob))).all() == []


def test_local_backend_ticket_from_another_process_is_an_explicit_error(monkeypatch):
    reset_worker_tickets_for_tests()
    bundle = _bundle()
    ticket = seal_vault_ticket(bundle, purpose="propagation")
    # Single process (the test suite, an inline dispatcher): the sealing process opens it.
    _, _, opened = open_vault_ticket(
        ticket, expected_purpose="propagation", expected_family_id=bundle.family_id
    )
    opened.zeroize()

    # A separate worker process has its own process-local root and can never open it.
    monkeypatch.setattr(wt, "WORKER_EPOCH_STORE", WorkerEpochStore())
    with pytest.raises(WorkerTicketError, match="DM_KMS_BACKEND=service"):
        open_vault_ticket(
            ticket, expected_purpose="propagation", expected_family_id=bundle.family_id
        )


# --- Single use is enforced cluster-wide ----------------------------------------


class _MemRedis:
    def __init__(self) -> None:
        self.data: dict[str, object] = {}

    async def get(self, key: str):
        return self.data.get(key)

    async def incr(self, key: str) -> int:
        self.data[key] = int(self.data.get(key, 0)) + 1  # type: ignore[call-overload]
        return int(self.data[key])  # type: ignore[call-overload]

    async def expire(self, key: str, ttl: int) -> None:
        return None

    async def set(self, key: str, value: str, **_kw) -> None:
        self.data.setdefault(key, value)

    async def delete(self, key: str) -> None:
        self.data.pop(key, None)


class _DownRedis:
    async def get(self, key: str):
        raise ConnectionError("redis down")

    incr = get


async def test_a_burned_ticket_is_refused_by_a_second_worker_process():
    reset_worker_tickets_for_tests()
    redis = _MemRedis()
    bundle = _bundle()
    ticket = seal_vault_ticket(bundle, purpose="parse_document")

    async with worker_vault_ticket(
        ticket, purpose="parse_document", family_id=bundle.family_id, redis=redis
    ) as bound:
        assert bound is True
    assert any(k.startswith("wt_burned:") for k in redis.data)

    # "Another worker": this process's ledgers are empty, only Redis remembers. Before the fix
    # the open path consulted the process-local dict alone, so this replay opened.
    wt._LOCAL_TICKET_OPENS.clear()
    wt._BURNED_TICKETS.clear()
    with pytest.raises(WorkerTicketError, match="already burned"):
        async with worker_vault_ticket(
            ticket, purpose="parse_document", family_id=bundle.family_id, redis=redis
        ):
            raise AssertionError("a burned ticket must not open")


async def test_the_open_budget_is_counted_in_redis_and_redis_down_fails_closed():
    reset_worker_tickets_for_tests()
    redis = _MemRedis()
    bundle = _bundle()
    ticket = seal_vault_ticket(bundle, purpose="parse_document")
    for _ in range(wt.MAX_TICKET_OPENS):
        with pytest.raises(RuntimeError, match="job crashed"):
            async with worker_vault_ticket(
                ticket, purpose="parse_document", family_id=bundle.family_id, redis=redis
            ):
                wt._LOCAL_TICKET_OPENS.clear()  # each try is a different worker process
                raise RuntimeError("job crashed")
    with pytest.raises(WorkerTicketError, match="retry budget exhausted"):
        async with worker_vault_ticket(
            ticket, purpose="parse_document", family_id=bundle.family_id, redis=redis
        ):
            raise AssertionError("the fourth open must be refused")

    fresh = seal_vault_ticket(bundle, purpose="parse_document")
    with pytest.raises(WorkerTicketError, match="redis unavailable"):
        async with worker_vault_ticket(
            fresh, purpose="parse_document", family_id=bundle.family_id, redis=_DownRedis()
        ):
            raise AssertionError("no admission without the shared ledger")


# --- Tickets leave ai_jobs.payload; a locked family is a recorded outcome ----


async def _queued_job(kind: str = KIND_PARSE_DOCUMENT) -> tuple[uuid.UUID, uuid.UUID]:
    async with _appdb.SessionLocal() as session:
        fam = Family(name="Ticket unit")
        session.add(fam)
        await session.flush()
        key = "document_id" if kind == KIND_PARSE_DOCUMENT else "explanation_id"
        with with_vault_bundle(_bundle(fam.id)):
            job = await enqueue_ai_job(
                session, family_id=fam.id, kind=kind, payload={key: str(uuid.uuid4())}
            )
        assert "_worker_ticket" in job.payload
        await session.commit()
        return job.id, fam.id


async def _job(job_id: uuid.UUID) -> AiJob:
    async with _appdb.SessionLocal() as session:
        job = await session.get(AiJob, job_id)
        assert job is not None
        return job


async def test_ticket_is_scrubbed_from_the_payload_when_a_job_succeeds(client, monkeypatch):
    reset_worker_tickets_for_tests()
    job_id, _ = await _queued_job()

    async def ran(*_a, **_kw):
        return "parsed"

    monkeypatch.setattr(ai_queue, "run_ai_job", ran)
    assert await process_next_ai_job(_appdb.SessionLocal, job_id=job_id) is True
    job = await _job(job_id)
    assert job.status == STATUS_DONE
    # Before the fix the sealed DK_Standard + ingest seed stayed in the row for good.
    assert "_worker_ticket" not in job.payload and "_ticket_family_id" not in job.payload
    assert "document_id" in job.payload


async def test_ticket_survives_a_retry_and_is_scrubbed_at_the_terminal_failure(client, monkeypatch):
    reset_worker_tickets_for_tests()
    job_id, _ = await _queued_job()

    async def boom(*_a, **_kw):
        raise RuntimeError("provider down")

    monkeypatch.setattr(ai_queue, "run_ai_job", boom)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        future = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(hours=attempt)
        assert await process_next_ai_job(_appdb.SessionLocal, job_id=job_id, now=future) is True
        job = await _job(job_id)
        if attempt < MAX_ATTEMPTS:
            assert job.status == STATUS_QUEUED and "_worker_ticket" in job.payload
        else:
            assert job.status == STATUS_FAILED and "_worker_ticket" not in job.payload


async def test_a_locked_family_is_a_recorded_terminal_outcome_not_a_silent_drop(
    client, monkeypatch, caplog
):
    reset_worker_tickets_for_tests()
    job_id, fam_id = await _queued_job(KIND_EXPLAIN_RECORD)
    from app.security.grant_context import vault_locked_exception

    async def locked(*_a, **_kw):
        raise vault_locked_exception(family_id=fam_id)

    monkeypatch.setattr(ai_queue, "run_ai_job", locked)
    before = ai_queue.LOCKED_JOB_COUNTS.get(KIND_EXPLAIN_RECORD, 0)
    with caplog.at_level(logging.WARNING, logger=ai_queue.logger.name):
        assert await process_next_ai_job(_appdb.SessionLocal, job_id=job_id) is True
    job = await _job(job_id)
    # Terminal on the FIRST try, with the reason, the ticket gone, counted and logged.
    assert (job.status, job.error, job.attempts) == (STATUS_FAILED, "vault_locked", 1)
    assert "_worker_ticket" not in job.payload
    assert ai_queue.LOCKED_JOB_COUNTS[KIND_EXPLAIN_RECORD] == before + 1
    line = next(r.getMessage() for r in caplog.records if "family keys unavailable" in r.message)
    assert f"kind={KIND_EXPLAIN_RECORD}" in line and f"family={fam_id}" in line
    assert "reason=vault_locked" in line


async def test_sweep_scrubs_tickets_from_finished_and_expired_rows(client):
    reset_worker_tickets_for_tests()
    done_id, _ = await _queued_job()
    old_id, _ = await _queued_job()
    live_id, _ = await _queued_job()
    stale_id, _ = await _queued_job()
    now = datetime.datetime.now(tz=datetime.UTC)
    async with _appdb.SessionLocal() as session:
        done, old, stale = (
            await session.get(AiJob, done_id),
            await session.get(AiJob, old_id),
            await session.get(AiJob, stale_id),
        )
        assert done and old and stale
        done.status = STATUS_DONE  # finished by a path that did not scrub (e.g. superseded)
        stale.status, stale.attempts = STATUS_RUNNING, MAX_ATTEMPTS
        stale.started_at = now - datetime.timedelta(hours=2)
        await session.commit()
    async with _appdb.SessionLocal() as session:
        # The worker died mid-run and the job is out of attempts: failed, ticket gone.
        assert await requeue_stale_ai_jobs(session) == 1
        await session.commit()
    assert "_worker_ticket" not in (await _job(stale_id)).payload

    async with _appdb.SessionLocal() as session:
        # ``old`` is still queued, but its ticket outlived VAULT_TICKET_TTL_SECONDS.
        later = now + datetime.timedelta(seconds=wt.VAULT_TICKET_TTL_SECONDS + 60)
        await session.execute(
            AiJob.__table__.update()
            .where(AiJob.id == live_id)
            .values(updated_at=later)  # a ticket sealed just now, at ``later``
        )
        assert await scrub_stale_tickets(session, now=later) == 2
        await session.commit()
    assert "_worker_ticket" not in (await _job(done_id)).payload
    assert "_worker_ticket" not in (await _job(old_id)).payload
    assert "_worker_ticket" in (await _job(live_id)).payload


# --- Mail staging envelopes -------------------------------------------------


def test_a_staged_email_never_outlives_the_worker_epoch_key_that_opens_it():
    # The worker epoch key for the bucket a mail arrives in lives until the END of the next
    # bucket: between one and two WORKER_EPOCH_TTL_SECONDS. 24 hours (the old value) outlived
    # it, leaving envelopes nothing could open.
    assert INBOUND_STAGING_TTL_SECONDS <= WORKER_EPOCH_TTL_SECONDS
    reset_worker_tickets_for_tests()
    fid, mid = uuid.uuid4(), uuid.uuid4()
    for offset in (0, WORKER_EPOCH_TTL_SECONDS - 1):  # sealed first and last in a bucket
        sealed_at = (int(time.time()) // WORKER_EPOCH_TTL_SECONDS) * WORKER_EPOCH_TTL_SECONDS
        sealed_at += offset
        blob = seal_worker_staging_blob(family_id=fid, message_id=mid, data=b"mail", now=sealed_at)
        last = sealed_at + INBOUND_STAGING_TTL_SECONDS
        assert (
            open_worker_staging_blob(
                blob, expected_family_id=fid, expected_message_id=mid, now=last
            )
            == b"mail"
        )
        with pytest.raises(WorkerTicketError, match="expired"):
            open_worker_staging_blob(
                blob, expected_family_id=fid, expected_message_id=mid, now=last + 1
            )


async def _staged_mail(client, monkeypatch, email: str) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    from app.config import get_settings
    from app.models.feature_flag import FeatureFlag
    from app.security.locks import acquire_family_crypto_lock
    from app.services.inbound_mail.policy import processor_policy, processor_policy_digest
    from tests.test_inbound_foundation import configure_processor_policy

    monkeypatch.setattr(get_settings(), "inbound_address_domain", "in.dossiermd.example")
    configure_processor_policy(monkeypatch)
    reg = await _opaque_register_helper(client, email=email, password="Staging-Envelope-Pass-1!")
    fid, uid = reg["family_id"], reg["user_id"]
    pol = processor_policy(get_settings())
    assert pol is not None
    now = datetime.datetime.now(tz=datetime.UTC)
    async with _appdb.SessionLocal() as session:
        session.add(FeatureFlag(key="email_in", default_enabled=True))
        addr = InboundAddress(
            user_id=uid,
            family_id=fid,
            token_hash=uuid.uuid4().hex * 2,
            token_wrapped="wrapped",
            slug=uuid.uuid4().hex[:8],
            enabled=True,
            processor_consent_version=pol.version,
            processor_consented_at=now,
            processor_policy_digest=processor_policy_digest(pol),
        )
        session.add(addr)
        await session.commit()
        addr_id = addr.id
    raw = (
        b"From: clinic@example.org\r\nTo: x@in.dossiermd.example\r\nSubject: Results\r\n"
        b"MIME-Version: 1.0\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nBody."
    )
    async with _appdb.SessionLocal() as session:
        await acquire_family_crypto_lock(session, fid, blocking=True)
        assert await _store(session, raw, _Target(addr_id, fid, uid), InboundVia.cli, "d1", now)
    async with _appdb.SessionLocal() as session:
        msg = await session.scalar(select(InboundMessage).where(InboundMessage.family_id == fid))
        job = await session.scalar(
            select(AiJob).where(AiJob.family_id == fid, AiJob.kind == KIND_INBOUND_MAIL)
        )
        assert msg is not None and job is not None
        return fid, msg.id, job.id


async def _staging(message_id: uuid.UUID) -> bytes | None:
    async with _appdb.SessionLocal() as session:
        return await session.scalar(
            select(InboundMessage.worker_staging_envelope).where(InboundMessage.id == message_id)
        )


async def test_staging_envelope_is_cleared_when_the_mail_fails(client, monkeypatch):
    from app.config import get_settings

    try:
        fid, msg_id, _ = await _staged_mail(client, monkeypatch, "staging-fail@example.com")
        assert await _staging(msg_id) is not None
        async with _appdb.SessionLocal() as session:
            assert await mark_failed(session, family_id=fid, message_id=msg_id) is True
            await session.commit()
        # Before the fix the 24-hour envelope stayed on a failed item.
        assert await _staging(msg_id) is None
    finally:
        get_settings.cache_clear()


async def test_staging_envelope_is_cleared_when_policy_pauses_the_mail(client, monkeypatch):
    from app.config import get_settings
    from app.services.ai_queue import AiJobClaim
    from app.services.inbound_mail import process as process_mod

    try:
        fid, msg_id, job_id = await _staged_mail(client, monkeypatch, "staging-pause@example.com")
        async with _appdb.SessionLocal() as session:
            job = await session.get(AiJob, job_id)
            assert job is not None
            job.status, job.attempts = "running", 1
            await session.commit()

        async def refused(*_a, **_kw):
            return False

        monkeypatch.setattr(process_mod, "_policy_allows", refused)
        async with _appdb.SessionLocal() as session:
            out = await process_inbound_message(session, msg_id, None, claim=AiJobClaim(job_id, 1))
        assert out == "policy_paused"
        assert await _staging(msg_id) is None
        async with _appdb.SessionLocal() as session:
            msg = await session.get(InboundMessage, msg_id)
            assert msg is not None and msg.status == InboundStatus.policy_paused
    finally:
        get_settings.cache_clear()


async def test_sweep_clears_expired_and_abandoned_staging_envelopes(client, monkeypatch):
    from app.config import get_settings

    try:
        _, msg_id, _ = await _staged_mail(client, monkeypatch, "staging-sweep@example.com")
        now = datetime.datetime.now(tz=datetime.UTC)
        async with _appdb.SessionLocal() as session:
            # Fresh and still waiting for its worker: the sweep leaves it alone.
            assert await clear_stale_staging(session, now=now) == 0
            await session.commit()
        assert await _staging(msg_id) is not None
        async with _appdb.SessionLocal() as session:
            # Past the staging lifetime: its worker epoch key is gone.
            late = now + datetime.timedelta(seconds=INBOUND_STAGING_TTL_SECONDS + 60)
            assert await clear_stale_staging(session, now=late) == 1
            await session.commit()
        assert await _staging(msg_id) is None
    finally:
        get_settings.cache_clear()


async def test_an_expired_staging_envelope_is_a_logged_recorded_outcome(
    client, monkeypatch, caplog
):
    from app.config import get_settings

    try:
        fid, msg_id, job_id = await _staged_mail(client, monkeypatch, "staging-exp@example.com")
        reset_worker_tickets_for_tests()
        # The worker reaches the mail after the envelope (and its epoch key) expired.
        real_open = wt.open_worker_staging_blob

        def late_open(blob, **kw):
            return real_open(blob, **kw, now=int(time.time()) + INBOUND_STAGING_TTL_SECONDS + 5)

        monkeypatch.setattr(wt, "open_worker_staging_blob", late_open)
        before = ai_queue.LOCKED_JOB_COUNTS.get(KIND_INBOUND_MAIL, 0)
        with caplog.at_level(logging.WARNING):
            assert await process_next_ai_job(_appdb.SessionLocal, job_id=job_id) is True
        job = await _job(job_id)
        assert (job.status, job.error) == (STATUS_FAILED, "ticket_unusable")
        assert ai_queue.LOCKED_JOB_COUNTS[KIND_INBOUND_MAIL] == before + 1
        messages = [r.getMessage() for r in caplog.records]
        assert any(
            "inbound staging envelope unusable" in m and str(fid) in m and "expired" in m
            for m in messages
        )
        async with _appdb.SessionLocal() as session:
            msg = await session.get(InboundMessage, msg_id)
            assert msg is not None and msg.status == InboundStatus.failed
        assert await _staging(msg_id) is None
    finally:
        get_settings.cache_clear()


def test_a_worker_process_states_at_startup_that_it_cannot_open_tickets(monkeypatch):
    from app.config import get_settings
    from app.security.worker_ticket import worker_process_ticket_problem

    settings = get_settings()
    monkeypatch.setattr(settings, "kms_backend", "local")
    monkeypatch.setattr(settings, "tno_mode", "compat")
    assert worker_process_ticket_problem() is None
    monkeypatch.setattr(settings, "tno_mode", "enforce")
    assert "DM_KMS_BACKEND=service" in (worker_process_ticket_problem() or "")

    monkeypatch.setattr(settings, "kms_backend", "service")
    store = WorkerEpochStore()
    monkeypatch.setattr(wt, "WORKER_EPOCH_STORE", store)
    assert "could not be fetched" in (worker_process_ticket_problem() or "")
    store._keyring["kid"] = (int(time.time()) + 60, xwing_keygen())
    assert worker_process_ticket_problem() is None


async def test_a_locked_family_is_recorded_by_the_reindex_job_and_the_scanner(
    client, monkeypatch, caplog
):
    from app.security.grant_context import vault_locked_exception
    from app.services import file_scan
    from app.tasks import InlineDispatcher
    from app.worker import main as worker_main

    fid = uuid.uuid4()

    async def locked_reindex(_session, family_id, full=False):
        raise vault_locked_exception(family_id=family_id)

    monkeypatch.setattr(worker_main, "reindex_family", locked_reindex)
    monkeypatch.setattr(worker_main, "SessionLocal", _appdb.SessionLocal)
    before = worker_main.LOCKED_JOB_COUNTS.get("reindex", 0)
    with caplog.at_level(logging.WARNING):
        assert await worker_main.reindex_family_job({"redis": None}, str(fid)) == 0
    # Before the fix: a bare ``return 0`` — no log line, no count.
    assert worker_main.LOCKED_JOB_COUNTS["reindex"] == before + 1
    assert any(
        "kind=reindex" in r.getMessage() and str(fid) in r.getMessage() for r in caplog.records
    )

    async def locked_read(*_a, **_kw):
        raise vault_locked_exception(family_id=fid)

    monkeypatch.setattr(file_scan, "read_scan_snapshot", locked_read)
    scans = file_scan.LOCKED_SCAN_COUNTS.get("document", 0)
    file_id = uuid.uuid4()
    async with _appdb.SessionLocal() as session:
        out = await file_scan.scan_stored_file(
            session, "document", file_id, scanner=object(), dispatcher=InlineDispatcher()
        )
    # Before the fix this was "unreachable": indistinguishable from the scanner being down,
    # and retried for ever.
    assert out == "locked"
    assert file_scan.LOCKED_SCAN_COUNTS["document"] == scans + 1
    assert any(
        "malware scan skipped" in r.getMessage() and str(file_id) in r.getMessage()
        for r in caplog.records
    )
