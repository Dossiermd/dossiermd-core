"""Named preparation probes backed by actual connector, indexer and parser services.

Only the listed domains are adapted here. Other plan seams keep their dedicated
runtime probes; this registry never manufactures results for unsupported kinds.
"""

import asyncio
import datetime
import json
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import select

from app.models.audit import AuditAction, AuditLog
from app.models.document import Document, ParseStatus
from app.models.embedding import DocumentChunk, RecordChunk
from app.models.integration import Integration
from app.models.measurement import Measurement, MetricType
from app.models.record import MedicalRecord
from app.rag import indexer
from app.rag.embeddings import StubEmbedder
from app.rag.vecmath import unpack_vector
from app.security import recovery
from app.security.field_aad import field_aad
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.rotation import rotate_family_dek
from app.services import libreview, oauth_health
from app.services.health_import import ImportedSample
from tests.crypto_write_cases import PRINCIPAL, seed_crypto_family, write_record
from tests.device_transport import open_family_cipher
from tests.test_connector_crypto_phases import AT, seed_integration

PREPARATION_CASES = (
    "oauth_fetch",
    "oauth_token_refresh",
    "libreview",
    "rag_record_embedding",
    "rag_document_embedding",
    "document_parse_extract",
    "document_parse_ocr",
    "document_parse_second_reader",
)
PREPARATION_VARIANTS = (
    *((kind, "rotation") for kind in PREPARATION_CASES),
    *(
        (kind, change)
        for kind in ("oauth_fetch", "oauth_token_refresh", "libreview")
        for change in ("reconnect", "disabled", "deleted")
    ),
    *(
        (kind, change)
        for kind in ("rag_record_embedding", "rag_document_embedding")
        for change in ("private", "deleted", "replaced")
    ),
    *(
        (kind, change)
        for kind in ("document_parse_extract", "document_parse_ocr", "document_parse_second_reader")
        for change in ("private", "claim_attempt")
    ),
)


@dataclass(frozen=True)
class PreparationHarness:
    db: Any
    monkeypatch: Any
    change: str = "rotation"
    fail: bool = False


@dataclass(frozen=True)
class PreparationResult:
    lock_available_during_prepare: bool
    target_row_available_during_prepare: bool
    fresh_key_used: bool
    old_grant_overwritten: bool
    stale_result_applied: bool
    partial_rows: int


async def _prepare_rotation(db, family_id):
    return await recovery.prepare_recovery_wrap(
        family_id, family_engine=db.engine if db.engine.dialect.name == "postgresql" else None
    )


async def _unwrap_ids(session, family_id, principal):
    return set(
        await session.scalars(
            select(AuditLog.id).where(
                AuditLog.family_id == family_id,
                AuditLog.actor_type == principal.actor_type,
                AuditLog.actor_id == principal.actor_id,
                AuditLog.action == AuditAction.key_unwrap,
            )
        )
    )


async def _available(db, session, family_id, model, row_id, principal, baseline, unwraps=1):
    assert not session.in_transaction()
    assert not session.info.get("family_crypto_locks")
    assert not session.info.get("family_crypto_leases")
    async with db.observer() as observer:
        lock = await acquire_family_crypto_lock(observer, family_id, blocking=False)
        row = await observer.scalar(
            select(model.id).where(model.id == row_id).with_for_update(nowait=True)
        )
        # Audit reasons are sanitized. Only a new, attributed committed
        # unwrap can prove this read phase; a setup audit must never satisfy it.
        audits = await _unwrap_ids(observer, family_id, principal)
        assert len(audits - baseline) == unwraps
        return bool(lock), row == row_id


async def _grant_rows(session, family_id):
    return tuple(
        (
            await session.execute(
                select(
                    Integration.id,
                    *(column for column in Integration.__table__.columns if column.key != "id"),
                )
                .where(Integration.family_id == family_id)
                .order_by(Integration.id)
            )
        ).all()
    )


def _changed_grants(before, after):
    old = {row[0]: tuple(row) for row in before}
    new = {row[0]: tuple(row) for row in after}
    return sum(old.get(row_id) != new.get(row_id) for row_id in old.keys() | new.keys())


async def _connector(harness, kind):
    db, patch, change = harness.db, harness.monkeypatch, harness.change
    if change not in {"rotation", "reconnect", "disabled", "deleted"}:
        raise ValueError(f"unsupported connector change: {change}")
    async with db.observer() as setup:
        row = await seed_integration(setup, "libreview" if kind == "libreview" else "oura")
        row_id, family_id = row.id, row.family_id
        baseline_unwraps = await _unwrap_ids(setup, family_id, PRINCIPAL)
    prepared = await _prepare_rotation(db, family_id) if change == "rotation" else None
    entered, release = asyncio.Event(), asyncio.Event()
    observed = []
    try:
        async with db.participant("named-connector-preparation") as participant:
            session = participant.session
            row = await session.get(Integration, row_id)

            async def park():
                # A pull after a token refresh follows the committed seal of the rotated
                # bundle (two more attributed unwraps: the locked grant check and the seal); the
                # refresh itself and LibreView do not.
                unwraps = 3 if kind == "oauth_fetch" else 1
                observed.append(
                    await _available(
                        db,
                        session,
                        family_id,
                        Integration,
                        row_id,
                        PRINCIPAL,
                        baseline_unwraps,
                        unwraps,
                    )
                )
                entered.set()
                await release.wait()

            async def refresh(client, provider, bundle):
                if kind == "oauth_token_refresh":
                    await park()
                return {**bundle, "access_token": "fresh", "refresh_token": "fresh-refresh"}

            async def fetch(*args, **kwargs):
                if kind != "oauth_token_refresh":
                    await park()
                if kind == "libreview":
                    return [libreview.GlucoseReading(AT, 108)], "eu", "pat-1"
                return oauth_health.FetchResult(
                    [ImportedSample(MetricType.heart_rate, 66, None, "bpm", AT, None, None)], []
                )

            patch.setattr(oauth_health, "ensure_fresh", refresh)
            patch.setattr(oauth_health, "fetch_readings", fetch)
            patch.setattr(libreview, "fetch_glucose", fetch)

            async def sync():
                operation = (
                    libreview.sync_integration
                    if kind == "libreview"
                    else oauth_health.sync_oauth_integration
                )
                result = await operation(session, row, PRINCIPAL)
                await session.commit()
                return result

            async def change_grant():
                await entered.wait()
                async with db.observer() as writer:
                    if change == "rotation":
                        await rotate_family_dek(writer, family_id, PRINCIPAL, prepared=prepared)
                    else:
                        await acquire_family_crypto_lock(writer, family_id, blocking=True)
                        current = await writer.scalar(
                            select(Integration).where(Integration.id == row_id).with_for_update()
                        )
                        if change == "deleted":
                            await writer.delete(current)
                        elif change == "disabled":
                            current.status = "disabled"
                        else:
                            current.connected_at = datetime.datetime(
                                2026, 10, 1, tzinfo=datetime.UTC
                            )
                            await oauth_health.store_bundle(
                                writer, current, {"access_token": "replacement"}, PRINCIPAL
                            )
                    await writer.commit()
                    baseline = await _grant_rows(writer, family_id)
                release.set()
                return baseline

            created, baseline = await db.run(sync, change_grant)
        async with db.observer() as observer:
            await acquire_family_crypto_lock(observer, family_id, blocking=True)
            final_grants = await _grant_rows(observer, family_id)
            assert len(final_grants) == (0 if change == "deleted" else 1)
            rows = list(
                await observer.scalars(
                    select(Measurement).where(Measurement.family_id == family_id)
                )
            )
            stale = change != "rotation"
            expected_count = 0 if stale else 1
            assert created == len(rows) == expected_count
            async with open_family_cipher(
                observer, family_id, PRINCIPAL, reason="verify named connector", for_write=False
            ) as cipher:
                readable = cipher.key_version == (2 if change == "rotation" else 1)
                for measurement in rows:
                    payload = json.loads(
                        cipher.decrypt_str(
                            measurement.value_ciphertext,
                            context=measurement.aad_context("value_ciphertext"),
                        )
                    )
                    if kind == "libreview":
                        assert measurement.unit == "mg/dL"
                    assert payload == {
                        "value": 108.0 if kind == "libreview" else 66.0,
                        "value2": None,
                    }
                grant = await observer.get(Integration, row_id)
                if grant is not None:
                    credentials = json.loads(
                        cipher.decrypt_str(
                            grant.credentials_ciphertext,
                            context=grant.aad_context("credentials_ciphertext"),
                        )
                    )
                    if not stale and kind != "libreview":
                        assert credentials["access_token"] == "fresh"
                    if change == "reconnect":
                        assert credentials == {"access_token": "replacement"}
            changed_grants = _changed_grants(baseline, final_grants) if stale else 0
            overwritten = bool(changed_grants)
            unexpected_rows = changed_grants + (
                len(rows) if stale else abs(len(rows) - expected_count)
            )
        assert observed
        return PreparationResult(
            all(item[0] for item in observed),
            all(item[1] for item in observed),
            readable,
            overwritten,
            stale and bool(unexpected_rows),
            unexpected_rows,
        )
    finally:
        release.set()
        if prepared is not None:
            prepared.close()


async def _rag(harness, kind):
    from tests.file_crypto_phase_cases import seed_file

    db, patch, change = harness.db, harness.monkeypatch, harness.change
    if change not in {"rotation", "private", "deleted", "replaced"}:
        raise ValueError(f"unsupported RAG change: {change}")
    document = kind == "rag_document_embedding"
    model, chunk_model = (Document, DocumentChunk) if document else (MedicalRecord, RecordChunk)
    expected_text = (
        "Synthetic RAG document"
        if document
        else "condition: Synthetic condition\nSynthetic record body\nnote: Synthetic details"
    )
    async with db.observer() as setup:
        if document:
            seed = await seed_file(setup, "document", parsing=True)
            row_id = seed.resource_id
            row = await setup.get(Document, row_id)
            async with open_family_cipher(
                setup, seed.family_id, PRINCIPAL, reason="synthetic RAG document"
            ) as cipher:
                row.text_ciphertext = cipher.encrypt_str(
                    expected_text, context=row.aad_context("text_ciphertext")
                )
                row.parse_status = ParseStatus.parsed
        else:
            seed = await seed_crypto_family(setup)
            row_id = (await write_record(setup, seed))[0].row_id
        await setup.commit()
        grant_control = await _grant_rows(setup, seed.family_id)
        principal = Principal.worker(indexer.WORKER_NAME)
        baseline_unwraps = await _unwrap_ids(setup, seed.family_id, principal)
    prepared = await _prepare_rotation(db, seed.family_id) if change == "rotation" else None
    entered, release = asyncio.Event(), asyncio.Event()
    observed = []
    try:
        async with db.participant("named-rag-preparation") as participant:
            session = participant.session

            class ParkedEmbedder(StubEmbedder):
                async def aembed_many(self, pieces):
                    assert pieces == [expected_text]
                    observed.append(
                        await _available(
                            db,
                            session,
                            seed.family_id,
                            model,
                            row_id,
                            principal,
                            baseline_unwraps,
                        )
                    )
                    entered.set()
                    await release.wait()
                    return await super().aembed_many(pieces)

            embedder = ParkedEmbedder(8)
            patch.setattr(indexer, "get_embedder", lambda: embedder)

            async def index():
                written = await indexer.reindex_family(session, seed.family_id, full=True)
                await session.commit()
                return written

            async def change_source():
                await entered.wait()
                async with db.observer() as writer:
                    if change == "rotation":
                        await rotate_family_dek(
                            writer, seed.family_id, PRINCIPAL, prepared=prepared
                        )
                    else:
                        await acquire_family_crypto_lock(writer, seed.family_id, blocking=True)
                        row = await writer.scalar(
                            select(model).where(model.id == row_id).with_for_update()
                        )
                        if change == "deleted":
                            await writer.delete(row)
                        elif change == "private":
                            row.exclude_from_processing = True
                        else:
                            async with open_family_cipher(
                                writer, seed.family_id, PRINCIPAL, reason="replace RAG source"
                            ) as cipher:
                                if document:
                                    row.text_ciphertext = cipher.encrypt_str(
                                        "Replacement document",
                                        context=row.aad_context("text_ciphertext"),
                                    )
                                else:
                                    row.title_ciphertext = cipher.encrypt_str(
                                        "Replacement source",
                                        context=row.aad_context("title_ciphertext"),
                                    )
                                row.content_version += 1
                    await writer.commit()
                release.set()

            written, _ = await db.run(index, change_source)
        async with db.observer() as observer:
            await acquire_family_crypto_lock(observer, seed.family_id, blocking=True)
            rows = list(
                await observer.scalars(
                    select(chunk_model).where(chunk_model.family_id == seed.family_id)
                )
            )
            stale = change != "rotation"
            assert written == len(rows) == (0 if stale else 1)
            async with open_family_cipher(
                observer, seed.family_id, PRINCIPAL, reason="verify named RAG", for_write=False
            ) as cipher:
                readable = cipher.key_version == (2 if change == "rotation" else 1)
                context = field_aad(
                    "document" if document else "record", row_id, "chunk_ciphertext"
                )
                for chunk in rows:
                    assert (
                        cipher.decrypt_str(chunk.chunk_ciphertext, context=context) == expected_text
                    )
                    assert unpack_vector(
                        cipher.decrypt(chunk.embedding_ciphertext, context=chunk.vector_aad())
                    ) == pytest.approx(embedder.embed(expected_text))
            grants = await _grant_rows(observer, seed.family_id)
            changed_grants = _changed_grants(grant_control, grants)
            overwritten = bool(changed_grants)
            partial = (len(rows) if stale else abs(len(rows) - 1)) + changed_grants
        assert observed
        return PreparationResult(
            all(item[0] for item in observed),
            all(item[1] for item in observed),
            readable,
            overwritten,
            stale and bool(partial),
            partial,
        )
    finally:
        release.set()
        if prepared is not None:
            prepared.close()


async def run_parked_preparation(harness, kind):
    if kind not in PREPARATION_CASES:
        raise ValueError(f"unsupported preparation kind: {kind}")
    with harness.monkeypatch.context() as patch:
        scoped = PreparationHarness(harness.db, patch, harness.change, harness.fail)
        if kind in {"oauth_fetch", "oauth_token_refresh", "libreview"}:
            return await _connector(scoped, kind)
        if kind.startswith("rag_"):
            return await _rag(scoped, kind)
        from tests.file_crypto_phase_cases import run_parked_document_preparation

        result = await run_parked_document_preparation(
            harness.db,
            patch,
            seam=kind.removeprefix("document_parse_"),
            change=harness.change,
            fail=harness.fail,
        )
        return PreparationResult(
            result.lock_available_during_prepare,
            result.target_row_available_during_prepare,
            result.fresh_key_used,
            result.old_grant_overwritten,
            result.stale_result_applied,
            result.partial_rows,
        )
