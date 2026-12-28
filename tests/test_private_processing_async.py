"""Processing consumers must exclude the complete current source closure before effects."""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db
from app.models.document import Document, ParseStatus, RecordDocumentLink
from app.models.family import FamilyMember
from app.security.principal import Principal
from tests.hub_helpers import ctx
from tests.policy_assertions import no_policy_effects
from tests.private_egress_helpers import source_row

pytestmark = [pytest.mark.asyncio, pytest.mark.security_foundation]


async def processing_case(client, *, private=True, collection=False):
    # Unique per case: the PG lane's database is shared, so a fixed address is taken by the
    # second test that uses it.
    token, fid, mid = await ctx(client, f"processing-source-{uuid.uuid4().hex[:12]}@example.com")
    async with db.SessionLocal() as session:
        parent = await source_row(
            session, "medical_records", fid, mid, exclude_from_processing=private
        )
        collection_id = (
            await source_row(session, "document_collections", fid, mid) if collection else None
        )
        document = await source_row(
            session,
            "documents",
            fid,
            mid,
            collection_id=collection_id,
            filename="Synthetic document.txt",
            text_ciphertext=b"forbidden-text",
            scan_status="clean",
            parse_status=ParseStatus.pending,
        )
        session.add(
            RecordDocumentLink(
                family_id=fid,
                record_id=parent,
                document_id=None if collection else document,
                collection_id=collection_id,
            )
        )
        panel = await source_row(session, "lab_panels", fid, mid, document_id=document)
        user_id = await session.scalar(select(FamilyMember.user_id).where(FamilyMember.id == mid))
        await session.commit()
    return SimpleNamespace(
        token=token,
        family_id=fid,
        member_id=mid,
        user_id=user_id,
        parent_id=parent,
        document_id=document,
        panel_id=panel,
    )


@pytest.mark.parametrize(
    "operation", ["index", "search_build", "structured", "parse", "explanation"]
)
@pytest.mark.parametrize("collection", [False, True])
async def test_private_parent_is_excluded_before_processing_effects(
    client, monkeypatch, frozen_app_clock, operation, collection
):
    case = await processing_case(client, collection=collection)
    from app.rag.indexer import reindex_family
    from app.rag.structured import gather_structured_context
    from app.schemas.record_explanations import SourceRef
    from app.services.documents import parse_document
    from app.services.record_explanations.sources import ExplanationUnavailable, load_source
    from app.services.search_index import _build

    async with db.SessionLocal() as session:
        with no_policy_effects(monkeypatch) as effects:
            if operation == "index":
                assert await reindex_family(session, case.family_id, full=True) == 0
            elif operation == "search_build":
                # _build returns (the index, the copy it caches); the index is what is read.
                built, _cached = await _build(session, case.family_id, Principal.worker("test"))
                assert built.entries == []
            elif operation == "structured":
                assert (
                    await gather_structured_context(
                        session,
                        case.family_id,
                        Principal.user(str(case.user_id)),
                        user_id=case.user_id,
                        member_id=case.member_id,
                    )
                    == []
                )
            elif operation == "parse":
                assert (
                    await parse_document(
                        session, case.document_id, Principal.worker("test"), immediate=True
                    )
                    == ParseStatus.skipped
                )
            else:
                with pytest.raises(ExplanationUnavailable):
                    await load_source(
                        session,
                        case.family_id,
                        SourceRef(kind="document", id=case.document_id),
                        Principal.user(str(case.user_id)),
                        user_id=case.user_id,
                    )
        effects.assert_zero()


@pytest.mark.parametrize("kind", ["document", "event"])
async def test_cached_search_rechecks_parent_closure(client, frozen_app_clock, kind):
    from app.api.search import _tier2_ids
    from app.services.search_index import SearchEntry

    case = await processing_case(client)
    async with db.SessionLocal() as session:
        source_id = case.document_id
        if kind == "event":
            source_id = await source_row(
                session, "calendar_events", case.family_id, case.member_id, record_id=case.parent_id
            )
            await session.commit()
        matches = [SearchEntry(kind, str(source_id), str(case.member_id), "stale", "", "stale")]
        assert await _tier2_ids(session, case.family_id, matches) == {(kind, source_id)}


async def test_stale_explanation_provenance_denied_before_request_decrypt(
    client, monkeypatch, frozen_app_clock
):
    from dataclasses import asdict

    from app.models.record_explanation import RecordExplanation, RecordExplanationSource
    from app.services.record_explanations.lifecycle import current_versions, load_request
    from app.services.record_explanations.sources import ExplanationUnavailable

    case = await processing_case(client)
    async with db.SessionLocal() as session:
        row = RecordExplanation(
            family_id=case.family_id,
            member_id=case.member_id,
            requested_by=case.user_id,
            selection_key="synthetic",
            request_ciphertext=b"forbidden-request",
            **asdict(current_versions()),
        )
        session.add(row)
        await session.flush()
        session.add(
            RecordExplanationSource(
                explanation_id=row.id,
                family_id=case.family_id,
                kind="document",
                source_id=case.document_id,
                ordinal=0,
            )
        )
        await session.commit()
        with no_policy_effects(monkeypatch) as effects:
            with pytest.raises(ExplanationUnavailable):
                await load_request(session, row, Principal.worker("test"))
        effects.assert_zero()


async def readable_case(client, *, collection=False):
    from app.models.lab import LabPanel
    from app.models.record import MedicalRecord
    from app.security.boundary import open_family_cipher

    case = await processing_case(client, private=False, collection=collection)
    async with db.SessionLocal() as session:
        record = await session.get(MedicalRecord, case.parent_id)
        document = await session.get(Document, case.document_id)
        panel = await session.get(LabPanel, case.panel_id)
        async with open_family_cipher(
            session,
            case.family_id,
            Principal.worker("fixture"),
            reason="synthetic processing fixture",
        ) as cipher:
            record.title_ciphertext = cipher.encrypt_str(
                "Public source", context=record.aad_context("title_ciphertext")
            )
            document.content_ciphertext = cipher.encrypt(
                b"Public document text", context=document.aad_context("content_ciphertext")
            )
            document.text_ciphertext = cipher.encrypt_str(
                "Public document text", context=document.aad_context("text_ciphertext")
            )
            panel.panel_name_ciphertext = cipher.encrypt_str(
                "Public panel", context=panel.aad_context("panel_name_ciphertext")
            )
        await session.commit()
    return case


async def test_public_processing_controls_produce_results(client, monkeypatch, frozen_app_clock):
    from app.rag.indexer import reindex_family
    from app.rag.retrieval import prepare_retrieval_query, retrieve_prepared
    from app.rag.structured import gather_structured_context
    from app.schemas.record_explanations import SourceRef
    from app.services.documents import parse_document
    from app.services.record_explanations.sources import load_source
    from app.services.search_index import _build

    case = await readable_case(client)
    async with db.SessionLocal() as session:
        with no_policy_effects(monkeypatch) as effects:
            assert await reindex_family(session, case.family_id, full=True) == 2
            await session.commit()
            prepared = await prepare_retrieval_query("Public")
            chunks = await retrieve_prepared(
                session, case.family_id, prepared, Principal.worker("test")
            )
            assert {chunk.source_id for chunk in chunks} == {case.parent_id, case.document_id}
            built, _cached = await _build(session, case.family_id, Principal.worker("test"))
            assert built.search("Public", 10)
            assert await gather_structured_context(
                session,
                case.family_id,
                Principal.user(str(case.user_id)),
                user_id=case.user_id,
                member_id=case.member_id,
            )
            snapshot = await load_source(
                session,
                case.family_id,
                SourceRef(kind="document", id=case.document_id),
                Principal.user(str(case.user_id)),
                user_id=case.user_id,
            )
            assert snapshot.canonical["text"] == "Public document text"
            await session.commit()
            assert (
                await parse_document(
                    session, case.document_id, Principal.worker("test"), immediate=True
                )
                == ParseStatus.parsed
            )
        assert effects.boundary_opens > 0
        assert effects.kms_unwraps == 0  # the family's own keys, never the key service
        assert effects.blob_loads == 1


@pytest.mark.parametrize("operation", ["index", "parse"])
async def test_vendor_await_privacy_flip_discards_result(
    client, monkeypatch, frozen_app_clock, operation
):
    from app.models.embedding import DocumentChunk, RecordChunk
    from app.models.record import MedicalRecord
    from app.rag import embeddings, indexer
    from app.services import documents

    case = await readable_case(client)
    calls = []
    async with db.SessionLocal() as session:

        async def flip():
            assert not session.in_transaction()
            async with db.SessionLocal() as other:
                await other.execute(
                    MedicalRecord.__table__.update()
                    .where(MedicalRecord.id == case.parent_id)
                    .values(exclude_from_processing=True)
                )
                await other.commit()
            calls.append("vendor")

        if operation == "index":
            embedder = embeddings.get_embedder()
            original = type(embedder).aembed_many

            async def embed(self, texts):
                await flip()
                return await original(self, texts)

            monkeypatch.setattr(type(embedder), "aembed_many", embed)
            assert await indexer.reindex_family(session, case.family_id, full=True) == 0
            assert list(await session.scalars(select(DocumentChunk))) == []
            assert list(await session.scalars(select(RecordChunk))) == []
        else:
            original = documents.prepare_document_parse

            async def prepare(*args, **kwargs):
                result = await original(*args, **kwargs)
                await flip()
                return result

            monkeypatch.setattr(documents, "prepare_document_parse", prepare)
            assert (
                await documents.parse_document(
                    session, case.document_id, Principal.worker("test"), immediate=True
                )
                != ParseStatus.parsed
            )
            current = await session.get(Document, case.document_id, populate_existing=True)
            assert current.content_version == 1
        assert calls == ["vendor"]


@pytest.mark.parametrize("dispatch", ["queued", "inline"])
async def test_delayed_parse_reauthorizes_after_commit(
    client, monkeypatch, frozen_app_clock, dispatch
):
    from app.models.ai_job import AiJob
    from app.models.record import MedicalRecord
    from app.services import ai_queue
    from app.tasks import InlineDispatcher, run_committed_followups

    case = await readable_case(client)
    async with db.SessionLocal() as producer:
        if dispatch == "inline":
            await InlineDispatcher().parse_document(
                producer, await producer.get(Document, case.document_id)
            )
            job = await producer.scalar(select(AiJob))
        else:
            job = await ai_queue.enqueue_ai_job(
                producer,
                family_id=case.family_id,
                kind=ai_queue.KIND_PARSE_DOCUMENT,
                payload={"document_id": str(case.document_id)},
            )
        await producer.commit()
        async with db.SessionLocal() as writer:
            await writer.execute(
                MedicalRecord.__table__.update()
                .where(MedicalRecord.id == case.parent_id)
                .values(exclude_from_processing=True)
            )
            await writer.commit()
        with no_policy_effects(monkeypatch) as effects:
            if dispatch == "inline":
                await run_committed_followups(producer, db.SessionLocal)
            else:
                assert await ai_queue.process_next_ai_job(
                    db.SessionLocal, job_id=job.id, immediate=True
                )
        effects.assert_zero()
    async with db.SessionLocal() as session:
        assert (await session.get(Document, case.document_id)).parse_status == ParseStatus.skipped
        assert (await session.get(AiJob, job.id)).status == ai_queue.STATUS_DONE


async def test_saved_explanation_cannot_use_foreign_provenance(
    client, monkeypatch, frozen_app_clock
):
    from dataclasses import asdict

    from app.models.record_explanation import RecordExplanation, RecordExplanationSource
    from app.services.record_explanations.lifecycle import current_versions, load_request
    from app.services.record_explanations.sources import ExplanationUnavailable

    foreign = await readable_case(client)
    _, fid, mid = await ctx(client, "artifact-owner@example.com")
    async with db.SessionLocal() as session:
        uid = await session.scalar(select(FamilyMember.user_id).where(FamilyMember.id == mid))
        row = RecordExplanation(
            family_id=fid,
            member_id=mid,
            requested_by=uid,
            selection_key="synthetic",
            request_ciphertext=b"must-not-decrypt",
            **asdict(current_versions()),
        )
        session.add(row)
        await session.flush()
        session.add(
            RecordExplanationSource(
                explanation_id=row.id,
                family_id=fid,
                kind="document",
                source_id=foreign.document_id,
                ordinal=0,
            )
        )
        await session.commit()
        with no_policy_effects(monkeypatch) as effects:
            with pytest.raises(ExplanationUnavailable):
                await load_request(session, row, Principal.worker("test"))
        effects.assert_zero()


@pytest.mark.parametrize("operation", ["search_build", "structured"])
async def test_processing_source_locks_respect_existing_read_caps(client, monkeypatch, operation):
    from app.models.record import MedicalRecord
    from app.rag import structured
    from app.services import search_index

    case = await readable_case(client)
    # A one-row budget makes expansion to all historical sources visible without a large fixture.
    from app.config import get_settings
    from app.services.records import create_record

    async with db.SessionLocal() as session:
        for title in ("Second public source", "Third public source"):
            await create_record(
                session,
                family_id=case.family_id,
                member_id=case.member_id,
                record_type="condition",
                title=title,
                principal=Principal.user(str(case.user_id)),
                exclude_from_processing=False,
            )
        await session.commit()
    monkeypatch.setattr(get_settings(), "search_cache_per_type_limit", 1)
    monkeypatch.setattr(structured, "_PER_DOMAIN", 1)
    module = search_index if operation == "search_build" else structured
    real = module.eligible_processing_sources
    checked = []

    async def observed(*args, **kwargs):
        checked.extend(
            ref.source_id for ref in kwargs["sources"] if ref.kind == MedicalRecord.__tablename__
        )
        return await real(*args, **kwargs)

    monkeypatch.setattr(module, "eligible_processing_sources", observed)
    async with db.SessionLocal() as session:
        if operation == "search_build":
            await search_index._build(session, case.family_id, Principal.worker("test"))
        else:
            await structured.gather_structured_context(
                session,
                case.family_id,
                Principal.user(str(case.user_id)),
                user_id=case.user_id,
                member_id=case.member_id,
            )
    assert len(set(checked)) <= (1 if operation == "search_build" else 2)


async def test_pat_processing_adapter_rechecks_private_source_directly(client, monkeypatch):
    import uuid

    from starlette.requests import Request

    from app.api.v1.supplements import list_supplements_v1
    from app.deps import resolve_api_caller
    from tests.test_api_v1 import _auth, _ctx, _mint

    token, fid, mid = await _ctx(client, "pat-processing-direct@example.com")
    created = await client.post(
        f"/families/{fid}/supplements",
        headers=_auth(token),
        json={"member_id": mid, "name": "Public regimen", "exclude_from_processing": False},
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    pat = await _mint(client, token, ["read"])
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/supplements",
            "headers": [(b"authorization", f"Bearer {pat}".encode())],
            "query_string": b"",
        }
    )

    async def direct():
        async with db.SessionLocal() as session:
            caller = await resolve_api_caller(request, f"Bearer {pat}", session)
            return await list_supplements_v1(request, uuid.UUID(mid), False, None, caller, session)

    assert [row.name for row in await direct()] == ["Public regimen"]
    changed = await client.patch(
        f"/families/{fid}/supplements/{sid}",
        headers=_auth(token),
        json={"exclude_from_processing": True},
    )
    assert changed.status_code == 200, changed.text
    with no_policy_effects(monkeypatch) as effects:
        assert await direct() == []
    effects.assert_zero()


@pytest.mark.parametrize("entry", ["queued", "inline", "worker_parse", "worker_index"])
async def test_delayed_processing_restarts_with_current_private_sources(client, monkeypatch, entry):
    from app.audit.log import AUDIT_FIXED_REASON
    from app.models.audit import AuditLog
    from app.services.ai_queue import KIND_PARSE_DOCUMENT, enqueue_ai_job, process_next_ai_job
    from app.tasks import InlineDispatcher, run_committed_followups
    from app.worker import main as worker

    case = await readable_case(client)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    async with db.SessionLocal() as producer:
        if entry == "queued":
            job = await enqueue_ai_job(
                producer,
                family_id=case.family_id,
                kind=KIND_PARSE_DOCUMENT,
                payload={"document_id": str(case.document_id)},
            )
        elif entry == "inline":
            await InlineDispatcher().parse_document(
                producer, await producer.get(Document, case.document_id)
            )
        await producer.commit()
        changed = await client.patch(
            f"/families/{case.family_id}/records/{case.parent_id}",
            headers={"Authorization": f"Bearer {case.token}"},
            json={"exclude_from_processing": True},
        )
        assert changed.status_code == 200, changed.text
        with no_policy_effects(monkeypatch) as effects:
            if entry == "queued":
                await process_next_ai_job(db.SessionLocal, job_id=job.id, immediate=True)
            elif entry == "inline":
                await run_committed_followups(producer, db.SessionLocal)
            elif entry == "worker_parse":
                assert await worker.parse_document_job({}, str(case.document_id)) == "skipped"
            else:
                assert await worker.reindex_family_job({}, str(case.family_id)) == 0
        effects.assert_zero()
    async with db.SessionLocal() as session:
        document = await session.get(Document, case.document_id)
        assert document.extraction_reviewed_at is None
        if entry != "worker_index":
            assert document.parse_status == ParseStatus.skipped
            assert await session.scalar(
                select(AuditLog.id).where(
                    AuditLog.resource == str(case.document_id),
                    AuditLog.reason == AUDIT_FIXED_REASON,
                    AuditLog.action == "document_parse",
                )
            )
