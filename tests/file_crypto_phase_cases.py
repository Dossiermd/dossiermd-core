"""Real-store scan/parse orchestration probes; only external preparation is replaced."""

import asyncio
import base64
import hashlib
import sys
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import undefer

from app.models.ai_job import AiJob
from app.models.audit import AuditAction, AuditLog
from app.models.document import Document, DocumentType, ParseStatus, ScanStatus
from app.models.family import FamilyMember
from app.models.family_key import FamilyKey
from app.models.integration import Integration
from app.models.schedule import Notification
from app.security import recovery
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.services import documents, file_scan
from app.services.ai_queue import AiJobClaim, claim_next_ai_job
from app.services.blob_codec import compress_blob, decompress_blob
from app.services.extract import Candidate
from app.services.malware import MalwareFound, ScanInterrupted, ScannerUnavailable
from app.services.sandbox import ExtractionCoverage, ParsedDocument
from app.tasks import InlineDispatcher
from tests.crypto_write_cases import CREATED_AT, DAY, PRINCIPAL, TAKEN_AT, seed_crypto_family
from tests.edition import MODULE_PREFIXES
from tests.key_change_helpers import change_family_keys

DOCUMENT_BYTES = b"Weight: 70 kg\n"
PHOTO_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
SCAN_PREPARATION_CASES = tuple(
    (kind, change, verdict)
    for kind in ("document", "member_photo")
    for change in ("unchanged", "rotation", "deleted", "replaced", "blocked", "private")
    if kind == "document" or change != "private"
    for verdict in ("clean", "infected", "down", "interrupted", "limit")
)
PARSE_PREPARATION_CASES = tuple(
    (seam, change, fail)
    for seam in ("extract", "ocr", "second_reader")
    for change in (
        "unchanged",
        "rotation",
        "deleted",
        "replaced",
        "private",
        "blocked",
        "claim_attempt",
        "claim_status",
    )
    for fail in (False, True)
)


@dataclass(frozen=True)
class FileSeed:
    family_id: UUID
    resource_id: UUID
    kind: str
    raw: bytes
    claim: AiJobClaim | None = None

    @property
    def model(self):
        return FamilyMember if self.kind == "member_photo" else Document


@dataclass(frozen=True)
class FilePhaseRaceResult:
    operation_pid: int
    rotation_pid: int
    observer_pid: int
    blocking_edge_seen: bool
    current_key_readable: bool
    snapshot_generation: int | None
    stale_result_applied: bool


@dataclass(frozen=True)
class FilePreparationResult:
    lock_available_during_prepare: bool
    target_row_available_during_prepare: bool
    fresh_key_used: bool
    stale_result_applied: bool
    partial_rows: int
    audit_committed_before_prepare: bool
    old_grant_overwritten: bool
    provider_calls: int = 1


@dataclass(frozen=True)
class LegacyParseJobResult:
    status: str
    parser_calls: int
    lock_available_during_prepare: bool
    target_row_available_during_prepare: bool
    audit_committed_before_prepare: bool
    current_key_readable: bool
    parse_audit_count: int
    reindex_jobs: int


async def run_legacy_parse_job(harness, monkeypatch, *, rotate):
    from app.services import extract_llm
    from app.worker import main as worker
    from tests.device_transport import open_families_on_the_server

    open_families_on_the_server(monkeypatch.setattr)
    async with harness.observer() as setup:
        seed = await seed_file(setup, "document", parsing=True)
        seen_unwraps = await _unwrap_ids(setup, seed, worker.DOCUMENT_PARSER_PRINCIPAL)
    prepared = await _prepare_rotation(harness, seed) if rotate else None
    sessions, probes = [], []
    calls = 0

    class WorkerSession(AsyncSession):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            sessions.append(self)

    factory = async_sessionmaker(harness.engine, class_=WorkerSession, expire_on_commit=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)

    async def parser(content_type, filename, data, **kwargs):
        nonlocal calls
        calls += 1
        assert len(sessions) == 1
        session = sessions[0]
        assert not session.in_transaction()
        assert not session.info.get("family_crypto_locks")
        assert not session.info.get("family_crypto_leases")
        assert data == seed.raw
        probes.append(
            await _probe(harness, seed, session, worker.DOCUMENT_PARSER_PRINCIPAL, seen_unwraps)
        )
        if rotate and calls == 1:
            await _mutate(harness, seed, "rotation", prepared)
        return ParsedDocument(
            "Weight: 70 kg",
            (),
            ExtractionCoverage(method="text", completeness="complete"),
        )

    async def ocr(*args, **kwargs):
        assert not sessions[0].in_transaction()
        assert not sessions[0].info.get("family_crypto_leases")
        return ""

    class Redis:
        def __init__(self):
            self.jobs = []
            self.events = []

        async def publish(self, channel, payload):
            assert not sessions[0].in_transaction()
            assert not sessions[0].info.get("family_crypto_locks")
            self.events.append((channel, payload))

        async def enqueue_job(self, name, family_id, **kwargs):
            assert not sessions[0].in_transaction()
            assert not sessions[0].info.get("family_crypto_leases")
            async with harness.observer() as observer:
                assert (
                    await observer.scalar(
                        select(Document.parse_status).where(Document.id == seed.resource_id)
                    )
                    is ParseStatus.parsed
                )
            self.jobs.append((name, family_id, kwargs))

    monkeypatch.setattr(documents, "parse_document_isolated", parser)
    monkeypatch.setattr(documents, "vision_read", ocr)
    monkeypatch.setattr(documents, "vision_ocr_available", lambda: False)
    monkeypatch.setattr(extract_llm, "llm_second_read_enabled", lambda: False)
    redis = Redis()
    try:
        status = await worker.parse_document_job({"redis": redis}, str(seed.resource_id))
        assert status == "parsed"
        assert len(redis.events) == 1
        assert len(redis.jobs) == 1
        assert redis.jobs[0][0:2] == ("reindex_family_job", str(seed.family_id))
        assert redis.jobs[0][2]["_job_id"] == f"reindex:{seed.family_id}"
        async with harness.observer() as observer:
            await acquire_family_crypto_lock(observer, seed.family_id, blocking=True)
            readable = await _readable(observer, seed, generation=2 if rotate else 1)
            row = await observer.get(Document, seed.resource_id)
            blob = await observer.scalar(
                select(Document.text_ciphertext).where(Document.id == seed.resource_id)
            )
            assert row.parse_status is ParseStatus.parsed
            assert row.extracted_count == 1
            async with open_family_cipher(
                observer, seed.family_id, PRINCIPAL, reason="verify legacy job", for_write=False
            ) as cipher:
                assert (
                    cipher.decrypt_str(blob, context=row.aad_context("text_ciphertext"))
                    == "Weight: 70 kg"
                )
            audits = list(
                await observer.scalars(
                    select(AuditLog).where(
                        AuditLog.family_id == seed.family_id,
                        AuditLog.action == AuditAction.document_parse,
                        AuditLog.resource == str(seed.resource_id),
                    )
                )
            )
            assert len(audits) == 1
            assert audits[0].actor_id == "document-parser"
        return LegacyParseJobResult(
            status,
            calls,
            all(probe[0] for probe in probes),
            all(probe[1] for probe in probes),
            all(probe[2] for probe in probes),
            readable,
            len(audits),
            len(redis.jobs),
        )
    finally:
        if prepared is not None:
            prepared.close()


async def seed_file(session, kind, *, parsing=False, with_claim=False):
    seed = await seed_crypto_family(session)
    raw = PHOTO_BYTES if kind == "member_photo" else DOCUMENT_BYTES
    resource_id = seed.member_id if kind == "member_photo" else uuid4()
    async with open_family_cipher(
        session, seed.family_id, PRINCIPAL, reason="synthetic file"
    ) as cipher:
        if kind == "member_photo":
            row = await session.get(FamilyMember, seed.member_id)
            row.photo_ciphertext = cipher.encrypt(
                compress_blob(raw), context=row.photo_aad("photo_ciphertext")
            )
            row.photo_storage_backend = "db"
            row.photo_storage_ref = None
            row.photo_size_bytes = len(raw)
            row.photo_content_type = "image/png"
            row.has_photo = True
            row.photo_scan_status = ScanStatus.pending
        else:
            row = Document(
                id=resource_id,
                family_id=seed.family_id,
                member_id=seed.member_id,
                filename="synthetic.txt",
                content_type="text/plain",
                size_bytes=len(raw),
                document_type=DocumentType.other,
                scan_status=ScanStatus.clean if parsing else ScanStatus.pending,
                parse_status=ParseStatus.pending if parsing else ParseStatus.skipped,
                storage_backend="db",
                created_at=CREATED_AT,
            )
            row.content_ciphertext = cipher.encrypt(
                compress_blob(raw), context=row.aad_context("content_ciphertext")
            )
            session.add(row)
    await session.flush()
    claim = None
    if with_claim:
        job = AiJob(
            family_id=seed.family_id,
            kind="parse_document",
            payload={"document_id": str(resource_id)},
            scheduled_at=TAKEN_AT,
            created_at=CREATED_AT,
        )
        session.add(job)
        await session.flush()
        claimed = await claim_next_ai_job(session, CREATED_AT, job_id=job.id)
        assert claimed is not None
        claim = AiJobClaim(claimed.id, claimed.attempts)
    await session.commit()
    return FileSeed(seed.family_id, resource_id, kind, raw, claim)


async def _state(session, seed):
    row = (
        await session.execute(
            select(*seed.model.__table__.columns).where(seed.model.id == seed.resource_id)
        )
    ).first()
    fields = (
        None
        if row is None
        else tuple(
            (name, hashlib.sha256(value).digest() if isinstance(value, bytes) else value)
            for name, value in row._mapping.items()
        )
    )
    jobs = tuple(
        (
            await session.execute(
                select(AiJob.id, AiJob.status, AiJob.attempts, AiJob.payload)
                .where(AiJob.family_id == seed.family_id)
                .order_by(AiJob.id)
            )
        ).all()
    )
    notifications = tuple(
        (
            await session.execute(
                select(Notification.id, Notification.kind)
                .where(Notification.family_id == seed.family_id)
                .order_by(Notification.id)
            )
        ).all()
    )
    domain_audits = tuple(
        (
            await session.execute(
                select(AuditLog.id, AuditLog.action, AuditLog.resource)
                .where(
                    AuditLog.family_id == seed.family_id,
                    AuditLog.action != AuditAction.key_unwrap,
                )
                .order_by(AuditLog.id)
            )
        ).all()
    )
    grants = tuple(
        (
            await session.execute(
                select(
                    Integration.id,
                    *(column for column in Integration.__table__.columns if column.key != "id"),
                )
                .where(Integration.family_id == seed.family_id)
                .order_by(Integration.id)
            )
        ).all()
    )
    return fields, jobs, notifications, domain_audits, grants


def _changed_rows(before, after):
    changed = int(before[0] != after[0])
    for previous, current in zip(before[1:], after[1:], strict=True):
        old = {row[0]: tuple(row) for row in previous}
        new = {row[0]: tuple(row) for row in current}
        changed += sum(old.get(row_id) != new.get(row_id) for row_id in old.keys() | new.keys())
    return changed


async def _readable(session, seed, *, generation=None):
    row = (
        await session.execute(
            select(*seed.model.__table__.columns).where(seed.model.id == seed.resource_id)
        )
    ).first()
    if row is None:
        return True
    fields = row._mapping
    async with open_family_cipher(
        session, seed.family_id, PRINCIPAL, reason="verify file phase", for_write=False
    ) as cipher:
        if generation is not None:
            assert cipher.key_version == generation
        instance = await session.get(seed.model, seed.resource_id)
        context = (
            instance.photo_aad("photo_ciphertext")
            if seed.kind == "member_photo"
            else instance.aad_context("content_ciphertext")
        )
        blob = (
            fields["photo_ciphertext"]
            if seed.kind == "member_photo"
            else fields["content_ciphertext"]
        )
        if blob:
            assert decompress_blob(cipher.decrypt(blob, context=context)) in {
                seed.raw,
                seed.raw + b"replacement",
            }
        if seed.kind != "member_photo":
            for name in (
                "text_ciphertext",
                "extraction_metadata_ciphertext",
                "llm_candidates_ciphertext",
            ):
                if fields[name]:
                    cipher.decrypt(fields[name], context=instance.aad_context(name))
    return True


async def _unwrap_ids(session, seed, principal):
    return set(
        await session.scalars(
            select(AuditLog.id).where(
                AuditLog.family_id == seed.family_id,
                AuditLog.actor_type == principal.actor_type,
                AuditLog.actor_id == principal.actor_id,
                AuditLog.action == AuditAction.key_unwrap,
            )
        )
    )


async def _probe(harness, seed, session, principal, seen_unwraps):
    assert not session.in_transaction()
    assert not session.info.get("family_crypto_locks")
    async with harness.observer() as probe:
        crypto = await acquire_family_crypto_lock(probe, seed.family_id, blocking=False)
        target = await probe.scalar(
            select(seed.model.id)
            .where(seed.model.id == seed.resource_id)
            .with_for_update(nowait=True)
        )
        # Reasons are sanitized. Require a fresh attributed read audit, so a
        # previously committed setup/read row cannot mask an unaudited phase.
        unwraps = await _unwrap_ids(probe, seed, principal)
        audited = len(unwraps - seen_unwraps) == 1
        seen_unwraps.update(unwraps)
        await probe.rollback()
    return bool(crypto), target == seed.resource_id, audited


async def _mutate(harness, seed, change, prepared):
    if change == "unchanged":
        return
    async with harness.observer() as session:
        if change == "rotation":
            await change_family_keys(session, seed.family_id, PRINCIPAL, prepared=prepared)
        else:
            await acquire_family_crypto_lock(session, seed.family_id, blocking=True)
            row = await session.scalar(
                select(seed.model)
                .where(seed.model.id == seed.resource_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if change == "deleted":
                await session.delete(row)
            elif change in {"claim_attempt", "claim_status"}:
                job = await session.scalar(
                    select(AiJob).where(AiJob.id == seed.claim.job_id).with_for_update()
                )
                if change == "claim_attempt":
                    job.attempts += 1
                else:
                    job.status = "queued"
                    job.started_at = None
            elif change == "private":
                row.exclude_from_processing = True
            elif change == "blocked":
                if seed.kind == "member_photo":
                    row.photo_scan_status = ScanStatus.blocked
                else:
                    row.scan_status = ScanStatus.blocked
            elif change == "replaced":
                async with open_family_cipher(
                    session, seed.family_id, PRINCIPAL, reason="replace synthetic file"
                ) as cipher:
                    if seed.kind == "member_photo":
                        row.photo_ciphertext = cipher.encrypt(
                            compress_blob(seed.raw + b"replacement"),
                            context=row.photo_aad("photo_ciphertext"),
                        )
                        row.photo_size_bytes = len(seed.raw) + 11
                    else:
                        row.content_ciphertext = cipher.encrypt(
                            compress_blob(seed.raw + b"replacement"),
                            context=row.aad_context("content_ciphertext"),
                        )
                        row.size_bytes = len(seed.raw) + 11
                        row.content_version += 1
        await session.commit()


async def _cached(session, seed):
    options = (
        (undefer(FamilyMember.photo_ciphertext),)
        if seed.kind == "member_photo"
        else (undefer(Document.content_ciphertext), undefer(Document.text_ciphertext))
    )
    return [
        await session.scalar(
            select(seed.model).where(seed.model.id == seed.resource_id).options(*options)
        ),
        await session.scalar(select(FamilyKey).where(FamilyKey.family_id == seed.family_id)),
    ]


async def _prepare_rotation(harness, seed):
    return await recovery.prepare_recovery_wrap(
        seed.family_id,
        family_engine=harness.engine if harness.engine.dialect.name == "postgresql" else None,
    )


async def _run_file_phase_operation(session, seed, *, parsing, phase, snapshot, finish):
    from tests.crypto_write_cases import (
        WRITE_COMMIT_OUTCOME,
        AbortWriterCommit,
        writer_commit_fault,
    )

    result = generation = None
    token = WRITE_COMMIT_OUTCOME.set(finish)
    try:
        with writer_commit_fault(session, seed, (AuditLog, seed.model)) as fault:
            try:
                if phase == "read":
                    current = await (
                        documents._read_document_parse(session, seed.resource_id, PRINCIPAL)
                        if parsing
                        else file_scan.read_scan_snapshot(session, seed.kind, seed.resource_id)
                    )
                    assert current is not None
                    generation = (
                        current.revision.file_revision.key_version
                        if parsing
                        else current.revision.key_version
                    )
                    assert decompress_blob(current.compressed) == seed.raw
                elif parsing:
                    parsed = documents.ParsedDocumentResult(
                        "Weight: 70 kg",
                        ExtractionCoverage(method="text", completeness="complete"),
                        1,
                        DAY,
                        None,
                    )
                    result = await documents.apply_document_parse(
                        session, snapshot.revision, parsed, PRINCIPAL
                    )
                else:
                    result = await file_scan.apply_scan_verdict(
                        session,
                        snapshot,
                        file_scan.ScanVerdict("clean"),
                        dispatcher=InlineDispatcher(),
                    )
                if session.in_transaction():
                    await session.flush()
                    await getattr(session, finish)()
                if finish == "rollback":
                    assert parsing and phase == "apply"  # Other phases own their commit.
                    return None, None
            except AbortWriterCommit:
                assert finish == "rollback" and fault.wrote_target and fault.aborted
                await session.rollback()
                return None, None
        return result, generation
    finally:
        WRITE_COMMIT_OUTCOME.reset(token)


async def run_file_phase_rotation_race(
    harness, monkeypatch, *, kind, phase, first, outcome="commit"
):
    from app.security import locks

    parsing = kind == "document_parse"
    actual_kind = "document" if parsing else kind
    async with harness.observer() as setup:
        seed = await seed_file(setup, actual_kind, parsing=parsing)
    snapshot = None
    if phase == "apply":
        async with harness.observer() as prepare:
            snapshot = await (
                documents._read_document_parse(prepare, seed.resource_id, PRINCIPAL)
                if parsing
                else file_scan.read_scan_snapshot(prepare, actual_kind, seed.resource_id)
            )
        assert snapshot is not None
    prepared = await _prepare_rotation(harness, seed)
    held, waiting = harness.checkpoint("file-holder"), harness.checkpoint("file-waiter")
    held.start.set()
    waiting.start.set()
    operation_result = None
    generation = None
    try:
        async with (
            harness.participant("file-phase") as operation,
            harness.participant("file-rotation") as rotation,
        ):
            holder = operation if first == "operation" else rotation
            waiter = rotation if first == "operation" else operation
            cached = [
                *(await _cached(operation.session, seed)),
                *(await _cached(rotation.session, seed)),
            ]
            assert all(row is not None for row in cached)
            real_lock = locks.acquire_family_crypto_lock
            acquired = set()

            async def gate(session, family_id, **kwargs):
                if (
                    family_id == seed.family_id
                    and session is waiter.session
                    and id(session) not in acquired
                ):
                    waiting.arrived.set()
                got = await real_lock(session, family_id, **kwargs)
                if got and family_id == seed.family_id and id(session) not in acquired:
                    acquired.add(id(session))
                    if session is holder.session:
                        await held.pause()
                return got

            for module in list(sys.modules.values()):
                if module is not None and getattr(module, "__name__", "").startswith(
                    MODULE_PREFIXES
                ):
                    for name, value in list(vars(module).items()):
                        if value is real_lock:
                            monkeypatch.setattr(module, name, gate)

            async def run_operation():
                nonlocal operation_result, generation
                if first != "operation":
                    await held.arrived.wait()
                operation_result, generation = await _run_file_phase_operation(
                    operation.session,
                    seed,
                    parsing=parsing,
                    phase=phase,
                    snapshot=snapshot,
                    finish=outcome if first == "operation" else "commit",
                )

            async def run_rotation():
                if first != "rotation":
                    await held.arrived.wait()
                await change_family_keys(
                    rotation.session, seed.family_id, PRINCIPAL, prepared=prepared
                )
                await rotation.session.flush()
                await getattr(rotation.session, outcome if first == "rotation" else "commit")()

            async def witness():
                await held.arrived.wait()
                await waiting.arrived.wait()
                await harness.assert_blocked(waiter.pid, holder.pid)
                held.release.set()

            await harness.run(run_operation, run_rotation, witness)
            async with harness.observer() as observer:
                observer_pid = await observer.scalar(text("SELECT pg_backend_pid()"))
                rotation_committed = first != "rotation" or outcome == "commit"
                readable = await _readable(
                    observer, seed, generation=2 if rotation_committed else 1
                )
                stale_expected = phase == "apply" and first == "rotation" and rotation_committed
                stale = stale_expected and operation_result not in {None, "gone"}
                if phase == "apply":
                    applied = not stale_expected and (first != "operation" or outcome == "commit")
                    row = await observer.get(seed.model, seed.resource_id)
                    assert (
                        row.photo_scan_status if actual_kind == "member_photo" else row.scan_status
                    ) is (ScanStatus.clean if parsing or applied else ScanStatus.pending)
                    if parsing:
                        assert row.parse_status is (
                            ParseStatus.parsed if applied else ParseStatus.pending
                        )
                        text_blob = await observer.scalar(
                            select(Document.text_ciphertext).where(Document.id == seed.resource_id)
                        )
                        assert (text_blob is not None) is applied
                return FilePhaseRaceResult(
                    operation.pid, rotation.pid, observer_pid, True, readable, generation, stale
                )
    finally:
        prepared.close()


async def run_parked_scan(harness, monkeypatch, *, kind, change, verdict):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "malware_scan_fail_closed", False)
    async with harness.observer() as setup:
        seed = await seed_file(setup, kind)
        seen_unwraps = await _unwrap_ids(setup, seed, file_scan.SCAN_PRINCIPAL)
    prepared = await _prepare_rotation(harness, seed) if change == "rotation" else None
    entered, release = asyncio.Event(), asyncio.Event()
    checks = ()
    try:
        async with harness.participant("parked-scan") as participant:
            session = participant.session

            class ParkedScanner:
                async def verdict(self, data, filename):
                    nonlocal checks
                    assert data == seed.raw
                    checks = await _probe(
                        harness, seed, session, file_scan.SCAN_PRINCIPAL, seen_unwraps
                    )
                    entered.set()
                    await release.wait()
                    if verdict == "infected":
                        raise MalwareFound(filename, "synthetic-signature")
                    if verdict == "down":
                        raise ScannerUnavailable("synthetic outage")
                    if verdict == "interrupted":
                        raise ScanInterrupted("synthetic interruption")
                    return verdict

            async def scan():
                return await file_scan.scan_stored_file(
                    session,
                    kind,
                    seed.resource_id,
                    scanner=ParkedScanner(),
                    dispatcher=InlineDispatcher(),
                )

            async def change_source():
                await entered.wait()
                await _mutate(harness, seed, change, prepared)
                async with harness.observer() as observer:
                    state = await _state(observer, seed)
                release.set()
                return state

            outcome, baseline = await harness.run(scan, change_source)
            async with harness.observer() as observer:
                after = await _state(observer, seed)
                readable = await _readable(
                    observer, seed, generation=2 if change == "rotation" else 1
                )
            partial_rows = _changed_rows(baseline, after) if change != "unchanged" else 0
            stale = bool(partial_rows)
            if change != "unchanged":
                assert outcome == "gone"
            else:
                assert (
                    outcome
                    == {
                        "clean": "clean",
                        "infected": "blocked",
                        "down": "unreachable",
                        "interrupted": "unreachable",
                        "limit": "blocked",  # fail-closed: a scan limit tombstones the file
                    }[verdict]
                )
            return FilePreparationResult(
                checks[0],
                checks[1],
                readable,
                stale,
                partial_rows,
                checks[2],
                baseline[-1] != after[-1],
            )
    finally:
        release.set()
        if prepared is not None:
            prepared.close()


async def run_parked_document_preparation(harness, monkeypatch, *, seam, change, fail):
    from app.services import extract_llm

    async with harness.observer() as setup:
        seed = await seed_file(setup, "document", parsing=True, with_claim=True)
        seen_unwraps = await _unwrap_ids(setup, seed, PRINCIPAL)
    prepared = await _prepare_rotation(harness, seed) if change == "rotation" else None
    entered, release = asyncio.Event(), asyncio.Event()
    checks = ()
    calls = 0
    try:
        async with harness.participant("parked-document") as participant:
            session = participant.session

            async def external():
                nonlocal checks, calls
                calls += 1
                assert not session.in_transaction()
                if calls == 1:
                    checks = await _probe(harness, seed, session, PRINCIPAL, seen_unwraps)
                    entered.set()
                    await release.wait()
                if fail:
                    raise ValueError("synthetic provider failure")

            async def parse(*args, **kwargs):
                assert not session.in_transaction()
                if seam == "extract":
                    await external()
                return ParsedDocument(
                    "Weight: 70 kg",
                    (b"synthetic-page",),
                    ExtractionCoverage(
                        method="text", pages_total=1, pages_read=1, completeness="complete"
                    ),
                )

            async def ocr(*args, **kwargs):
                assert not session.in_transaction()
                if seam == "ocr":
                    await external()
                    return "Weight: 71 kg"
                return ""

            async def second_read(*args, **kwargs):
                await external()
                return [Candidate("weight", 72.0, None, "kg", "Weight: 72 kg", source="llm")], []

            monkeypatch.setattr(documents, "parse_document_isolated", parse)
            monkeypatch.setattr(documents, "vision_read", ocr)
            monkeypatch.setattr(documents, "vision_ocr_available", lambda: True)
            monkeypatch.setattr(
                extract_llm, "llm_second_read_enabled", lambda: seam == "second_reader"
            )
            monkeypatch.setattr(extract_llm, "second_read", second_read)

            async def run_parse():
                status = await documents.parse_document(
                    session, seed.resource_id, PRINCIPAL, claim=seed.claim
                )
                await session.commit()
                return status

            async def change_source():
                await entered.wait()
                await _mutate(harness, seed, change, prepared)
                async with harness.observer() as observer:
                    state = await _state(observer, seed)
                release.set()
                return state

            status, baseline = await harness.run(run_parse, change_source)
            async with harness.observer() as observer:
                after = await _state(observer, seed)
                readable = await _readable(
                    observer, seed, generation=2 if change == "rotation" else 1
                )
                if change in {"unchanged", "rotation"}:
                    expected_failure = fail and seam != "second_reader"
                    assert status is (
                        ParseStatus.failed if expected_failure else ParseStatus.parsed
                    )
                    stored = (
                        await observer.execute(
                            select(
                                Document.text_ciphertext,
                                Document.extraction_metadata_ciphertext,
                                Document.llm_candidates_ciphertext,
                            ).where(Document.id == seed.resource_id)
                        )
                    ).one()
                    assert bool(stored.text_ciphertext) is not expected_failure
                    assert bool(stored.extraction_metadata_ciphertext) is not expected_failure
                    assert bool(stored.llm_candidates_ciphertext) is (
                        seam == "second_reader" and not fail
                    )
            partial_rows = (
                _changed_rows(baseline, after) if change not in {"unchanged", "rotation"} else 0
            )
            stale = bool(partial_rows)
            return FilePreparationResult(
                checks[0],
                checks[1],
                readable,
                stale,
                partial_rows,
                checks[2],
                baseline[-1] != after[-1],
                calls,
            )
    finally:
        release.set()
        if prepared is not None:
            prepared.close()
