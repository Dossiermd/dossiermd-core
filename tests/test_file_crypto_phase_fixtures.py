"""Execute the PG proof inputs locally; these tests make no lock-contention claim."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.ai_job import AiJob
from app.models.audit import AuditAction, AuditLog
from app.models.document import Document, ParseStatus
from app.security.locks import acquire_family_crypto_lock
from app.services import documents, file_scan
from app.services.blob_codec import decompress_blob
from app.services.sandbox import ExtractionCoverage
from app.tasks import InlineDispatcher
from tests import file_crypto_phase_cases as file_cases
from tests.crypto_write_cases import PRINCIPAL
from tests.device_transport import open_family_cipher
from tests.file_crypto_phase_cases import (
    run_legacy_parse_job,
    run_parked_document_preparation,
    run_parked_scan,
    seed_file,
)

pytestmark = [
    pytest.mark.security_foundation,
    pytest.mark.usefixtures("configured_parser_client"),
]


@pytest.mark.parametrize("rotate", [False, True])
async def test_legacy_parse_job_runs_committed_unlocked_preparation(
    db_session, monkeypatch, rotate
):
    result = await run_legacy_parse_job(
        LocalPreparationHarness(db_session.bind), monkeypatch, rotate=rotate
    )
    assert result.status == "parsed"
    assert result.parser_calls == (2 if rotate else 1)
    assert result.audit_committed_before_prepare
    assert result.current_key_readable
    assert result.parse_audit_count == 1
    assert result.reindex_jobs == 1


class LocalPreparationHarness:
    """Real SQLite sessions to validate preparation inputs without a PG lock claim."""

    def __init__(self, engine):
        self.engine = engine
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)

    def observer(self):
        return self.sessions()

    @asynccontextmanager
    async def participant(self, name):
        async with self.sessions() as session:
            yield SimpleNamespace(session=session)

    async def run(self, *operations):
        return await asyncio.wait_for(asyncio.gather(*(op() for op in operations)), timeout=30)


@pytest.mark.parametrize(
    "kind,change,verdict",
    [
        *(
            ("document", "unchanged", verdict)
            for verdict in ("clean", "infected", "down", "interrupted", "limit")
        ),
        ("member_photo", "replaced", "infected"),
        ("document", "rotation", "clean"),
    ],
)
async def test_scan_preparation_proof_fixture_runs(db_session, monkeypatch, kind, change, verdict):
    result = await run_parked_scan(
        LocalPreparationHarness(db_session.bind),
        monkeypatch,
        kind=kind,
        change=change,
        verdict=verdict,
    )
    assert result.audit_committed_before_prepare
    assert result.fresh_key_used
    assert not result.stale_result_applied


@pytest.mark.parametrize(
    "seam,change,fail",
    [
        *(
            (seam, change, fail)
            for seam in ("extract", "ocr", "second_reader")
            for change in ("unchanged", "rotation")
            for fail in (False, True)
        ),
        ("extract", "private", False),
        ("ocr", "claim_attempt", True),
        ("second_reader", "claim_status", False),
    ],
)
async def test_parse_preparation_proof_fixture_runs(db_session, monkeypatch, seam, change, fail):
    result = await run_parked_document_preparation(
        LocalPreparationHarness(db_session.bind),
        monkeypatch,
        seam=seam,
        change=change,
        fail=fail,
    )
    assert result.audit_committed_before_prepare
    assert result.fresh_key_used
    assert not result.stale_result_applied
    if change == "rotation":
        assert result.provider_calls == 2


@pytest.mark.parametrize("kind", ["document", "member_photo", "document_parse"])
@pytest.mark.parametrize("audit", ["current", "missing", "other_actor"])
async def test_file_read_probe_requires_a_fresh_attributed_audit(
    db_session, monkeypatch, kind, audit
):
    from app.security import boundary

    parsing = kind == "document_parse"
    seed = await seed_file(db_session, "document" if parsing else kind, parsing=parsing)
    principal = PRINCIPAL if parsing else file_scan.SCAN_PRINCIPAL
    async with open_family_cipher(
        db_session, seed.family_id, principal, reason="previous synthetic read", for_write=False
    ):
        pass
    await db_session.commit()
    seen_unwraps = await file_cases._unwrap_ids(db_session, seed, principal)
    assert seen_unwraps
    await db_session.rollback()
    record_audit = boundary.record_audit

    async def read_audit(session, **kwargs):
        if audit == "missing":
            return None
        if audit == "other_actor":
            kwargs["actor_id"] = "another-worker"
        return await record_audit(session, **kwargs)

    monkeypatch.setattr(boundary, "record_audit", read_audit)
    snapshot = await (
        documents._read_document_parse(db_session, seed.resource_id, principal)
        if parsing
        else file_scan.read_scan_snapshot(db_session, kind, seed.resource_id)
    )
    assert snapshot is not None
    assert decompress_blob(snapshot.compressed) == seed.raw
    checks = await file_cases._probe(
        LocalPreparationHarness(db_session.bind), seed, db_session, principal, seen_unwraps
    )
    assert checks[2] is (audit == "current")


@pytest.mark.parametrize("change", ["current", "attempt", "status", "deleted"])
async def test_private_parse_skip_requires_current_job_claim(db_session, change):
    seed = await seed_file(db_session, "document", parsing=True, with_claim=True)
    await acquire_family_crypto_lock(db_session, seed.family_id, blocking=True)
    document = await db_session.get(Document, seed.resource_id)
    job = await db_session.get(AiJob, seed.claim.job_id)
    document.exclude_from_processing = True
    document.parse_status = ParseStatus.parsed
    if change == "attempt":
        job.attempts += 1
    elif change == "status":
        job.status = "done"
    elif change == "deleted":
        await db_session.delete(job)
    await db_session.commit()

    assert (
        await documents._read_document_parse(db_session, seed.resource_id, PRINCIPAL, seed.claim)
        is None
    )
    expected = ParseStatus.skipped if change == "current" else ParseStatus.parsed
    assert (
        await db_session.scalar(
            select(Document.parse_status).where(Document.id == seed.resource_id)
        )
        is expected
    )
    audits = (
        await db_session.scalars(
            select(AuditLog).where(
                AuditLog.family_id == seed.family_id,
                AuditLog.action == AuditAction.document_parse,
            )
        )
    ).all()
    assert len(audits) == (1 if change == "current" else 0)


@pytest.mark.parametrize("kind", ["document", "member_photo"])
async def test_scan_proof_fixture_runs_real_read_and_apply(db_session, kind):
    seed = await seed_file(db_session, kind)
    snapshot = await file_scan.read_scan_snapshot(db_session, kind, seed.resource_id)
    assert snapshot is not None
    assert decompress_blob(snapshot.compressed) == seed.raw
    assert not db_session.in_transaction()
    assert (
        await file_scan.apply_scan_verdict(
            db_session, snapshot, file_scan.ScanVerdict("clean"), dispatcher=InlineDispatcher()
        )
        == "clean"
    )


async def test_parse_proof_fixture_preserves_a_real_job_claim(db_session):
    seed = await seed_file(db_session, "document", parsing=True, with_claim=True)
    snapshot = await documents._read_document_parse(
        db_session, seed.resource_id, PRINCIPAL, seed.claim
    )
    assert snapshot is not None
    assert snapshot.revision.claim == seed.claim
    assert not db_session.in_transaction()
    result = documents.ParsedDocumentResult(
        "Weight: 70 kg", ExtractionCoverage(method="text", completeness="complete"), 1, None, None
    )
    assert (
        await documents.apply_document_parse(db_session, snapshot.revision, result, PRINCIPAL)
        is ParseStatus.parsed
    )
    await db_session.commit()
    blob = await db_session.scalar(
        select(Document.text_ciphertext).where(Document.id == seed.resource_id)
    )
    row = await db_session.get(Document, seed.resource_id)
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="verify parse fixture", for_write=False
    ) as cipher:
        assert (
            cipher.decrypt_str(blob, context=row.aad_context("text_ciphertext")) == "Weight: 70 kg"
        )


@pytest.mark.parametrize("kind", ["document", "member_photo", "document_parse"])
@pytest.mark.parametrize("phase", ["read", "apply"])
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_file_phase_holder_finalization_uses_real_transaction(
    db_session, kind, phase, outcome
):
    parsing = kind == "document_parse"
    seed = await seed_file(db_session, "document" if parsing else kind, parsing=parsing)
    snapshot = None
    if phase == "apply":
        snapshot = await (
            documents._read_document_parse(db_session, seed.resource_id, PRINCIPAL)
            if parsing
            else file_scan.read_scan_snapshot(db_session, seed.kind, seed.resource_id)
        )
        assert snapshot is not None
    before = await file_cases._state(db_session, seed)
    unwraps = (
        select(func.count())
        .select_from(AuditLog)
        .where(AuditLog.family_id == seed.family_id, AuditLog.action == AuditAction.key_unwrap)
    )
    unwraps_before = await db_session.scalar(unwraps)
    await db_session.rollback()

    applied, generation = await file_cases._run_file_phase_operation(
        db_session, seed, parsing=parsing, phase=phase, snapshot=snapshot, finish=outcome
    )
    assert not db_session.in_transaction()
    after = await file_cases._state(db_session, seed)
    unwraps_after = await db_session.scalar(unwraps)
    if outcome == "rollback":
        assert applied is None
        assert generation is None
        assert after == before
        assert unwraps_after == unwraps_before
    elif phase == "read":
        assert generation == 1
        assert after == before
        assert unwraps_after == unwraps_before + 1
    else:
        assert applied == (ParseStatus.parsed if parsing else "clean")
        assert after != before
