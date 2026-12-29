"""Encrypted persistence, restart binding, current-reader freshness and disaster recovery."""

import io
import json
import zipfile
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import delete, inspect, select, update

import app.db as db
from app.deps import CurrentUser
from app.models.document import Document, DocumentType, ParseStatus
from app.models.family import Membership, Role
from app.models.feature_flag import FeatureFlag
from app.models.lab import LabResult
from app.models.record import MedicalRecord
from app.models.user import User
from app.schemas.record_explanations import ExplanationCreate, SourceRef
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.private_egress import lock_source_egress_families
from app.services.record_explanations.generation import basic_result
from app.services.record_explanations.sources import (
    ExplanationUnavailable,
    load_source,
    prepare_evidence,
)
from tests.restore_helpers import replay_restored, restore_in_scope
from tests.test_record_explanation_sources import _create
from tests.test_scaling_backup import _auth, _ctx

NOW = datetime(2026, 9, 21, tzinfo=UTC)


async def _setup(client, *, kind="record"):
    ctx = await _ctx(client, f"lifecycle-{uuid4()}@example.com")
    if kind == "document":
        async with db.SessionLocal() as session:
            document = Document(
                id=uuid4(),
                family_id=UUID(ctx[1]),
                member_id=UUID(ctx[2]),
                filename="synthetic.txt",
                content_type="text/plain",
                size_bytes=6,
                document_type=DocumentType.other,
                parse_status=ParseStatus.parsed,
            )
            async with open_family_cipher(
                session, UUID(ctx[1]), Principal.worker("fixture"), reason="synthetic document"
            ) as cipher:
                document.content_ciphertext = cipher.encrypt(
                    b"source", context=document.aad_context("content_ciphertext")
                )
                document.text_ciphertext = cipher.encrypt_str(
                    "source", context=document.aad_context("text_ciphertext")
                )
                document.extraction_metadata_ciphertext = cipher.encrypt_str(
                    '{"method":"native","completeness":"complete"}',
                    context=document.aad_context("extraction_metadata_ciphertext"),
                )
            session.add(document)
            await session.commit()
            source = {"id": str(document.id)}
    else:
        source = await _create(client, ctx[:3], kind)
    uid = UUID((await client.get("/me", headers=_auth(ctx[0]))).json()["id"])
    async with db.SessionLocal() as session:
        session.add(FeatureFlag(key="record_explanations", default_enabled=True))
        await session.commit()
    return ctx, uid, SourceRef(kind=kind, id=source["id"])


async def _persist(session, ctx, uid, ref, *, related=(), state="basic", block_ids=None):
    from app.services.record_explanations.lifecycle import create_artifact, store_result

    principal = Principal.user(str(uid))
    # A write starts its own transaction with the writer's freeze, as ``request_explanation`` does.
    await session.commit()
    await lock_source_egress_families(session, family_id=UUID(ctx[1]), sources=())
    sources = [
        await load_source(session, UUID(ctx[1]), r, principal, user_id=uid) for r in [ref, *related]
    ]
    req = ExplanationCreate(source=ref, related_sources=list(related), block_ids=block_ids)
    blocks = prepare_evidence(sources, block_ids)
    row = await create_artifact(
        session,
        UUID(ctx[1]),
        req,
        sources,
        blocks,
        principal,
        requested_by=uid,
        generation_identity="a" * 64 if state == "ready" else None,
    )
    if state in {"basic", "ready"}:
        result = basic_result(sources, blocks, now=NOW)
        if state == "ready":
            from app.schemas.record_explanations import GenerationProvenance

            result = result.model_copy(
                update={
                    "mode": "explanation",
                    "provenance": GenerationProvenance(
                        generation_identity="a" * 64,
                        model="synthetic",
                        prompt_version="record-explanation-v1",
                        profile_version="fixture-v1",
                        tokenizer_revision="fixture-v1",
                        evidence_builder_version="1",
                    ),
                }
            )
        await store_result(session, row, result, principal)
    else:
        row.state = state
    await session.commit()
    return row, sources, blocks


async def _read(session, ctx, uid, explanation_id):
    from app.services.record_explanations.lifecycle import read_explanation

    user = await session.get(User, uid)
    from app.services.record_explanations.generation import GenerationContext

    out = await read_explanation(
        session,
        UUID(ctx[1]),
        explanation_id,
        CurrentUser(user, Principal.user(str(uid))),
        generation_context=GenerationContext(
            configuration_id="a" * 64, available=True, reason=None
        ),
    )
    await session.commit()  # A request ends here: a write after it starts its own transaction.
    return out


async def test_encrypted_request_result_and_source_links_survive_restart(client):
    from app.models.record_explanation import RecordExplanation, RecordExplanationSource
    from app.services.record_explanations.lifecycle import load_request

    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:
        row, sources, blocks = await _persist(session, ctx, uid, ref, state="ready")
        rid = row.id
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, rid)
        assert {"request_ciphertext", "payload_ciphertext"} <= inspect(row).unloaded
        envelope = await load_request(session, row, Principal.user(str(uid)))
        assert envelope.request.source == ref
        assert envelope.selected_block_ids == [b.id for b in blocks]
        assert envelope.revisions[0].revision == sources[0].revision
        links = list(
            (
                await session.scalars(
                    select(RecordExplanationSource).where(
                        RecordExplanationSource.explanation_id == rid
                    )
                )
            ).all()
        )
        assert [(link.kind, link.source_id, link.ordinal) for link in links] == [
            ("record", ref.id, 0)
        ]
        out = await _read(session, ctx, uid, rid)
        assert out.state == "ready"
        assert out.result.sources[0].canonical["body"] == "Exact body"
        await session.refresh(row, ["request_ciphertext", "payload_ciphertext"])
        assert b"Exact body" not in row.payload_ciphertext
        assert sources[0].revision.encode() not in row.request_ciphertext
        assert blocks[0].id.encode() not in row.request_ciphertext
        async with open_family_cipher(
            session, UUID(ctx[1]), Principal.user(str(uid)), reason="verify AAD", for_write=False
        ) as cipher:
            for blob in [row.request_ciphertext, row.payload_ciphertext]:
                with pytest.raises(InvalidTag):
                    cipher.decrypt(blob, context=f"record_explanation:{uuid4()}".encode())


async def test_selection_identity_is_semantic_opaque_mode_sensitive_and_primary_sensitive(client):
    from app.services.record_explanations.lifecycle import selection_key

    ctx, uid, ref = await _setup(client)
    other = await _create(client, ctx[:3], body="Other source")
    another = await _create(client, ctx[:3], body="Third source")
    refs = [
        ref,
        SourceRef(kind="record", id=other["id"]),
        SourceRef(kind="record", id=another["id"]),
    ]
    async with db.SessionLocal() as session:
        sources = [
            await load_source(session, UUID(ctx[1]), r, Principal.user(str(uid)), user_id=uid)
            for r in refs
        ]
    blocks = prepare_evidence(sources, None)
    req = ExplanationCreate(source=ref, related_sources=refs[1:])
    key = selection_key(req, sources, blocks)
    reordered = ExplanationCreate(
        source=ref,
        related_sources=list(reversed(refs[1:])),
        block_ids=[b.id for b in reversed(blocks)],
    )
    assert selection_key(reordered, list(reversed(sources)), list(reversed(blocks))) == key
    changed = [
        s.model_copy(update={"revision": "changed-sensitive-hash", "title": "Other title"})
        for s in sources
    ]
    assert selection_key(req, changed, blocks) == key
    assert selection_key(req.model_copy(update={"refresh": True}), sources, blocks) == key
    assert selection_key(req.model_copy(update={"mode": "basic"}), sources, blocks) != key
    assert (
        selection_key(
            ExplanationCreate(source=refs[1], related_sources=[ref, refs[2]]), sources, blocks
        )
        != key
    )
    selected = [blocks[0]]
    assert (
        selection_key(req.model_copy(update={"block_ids": [selected[0].id]}), sources, selected)
        != key
    )


async def test_lifecycle_rejects_related_only_selection(client):
    from app.services.record_explanations.lifecycle import create_artifact

    ctx, uid, ref = await _setup(client)
    other = await _create(client, ctx[:3])
    related = SourceRef(kind="record", id=other["id"])
    async with db.SessionLocal() as session:
        principal = Principal.user(str(uid))
        await lock_source_egress_families(session, family_id=UUID(ctx[1]), sources=())
        sources = [
            await load_source(session, UUID(ctx[1]), r, principal, user_id=uid)
            for r in [ref, related]
        ]
        blocks = sources[1].blocks
        req = ExplanationCreate(
            source=ref, related_sources=[related], block_ids=[b.id for b in blocks]
        )
        with pytest.raises(ExplanationUnavailable, match="invalid_selection"):
            await create_artifact(
                session, UUID(ctx[1]), req, sources, blocks, principal, requested_by=uid
            )


@pytest.mark.parametrize("kind", ["record", "lab_panel", "supplement", "document"])
async def test_actual_rotation_preserves_current_read_and_queued_request_binding(client, kind):
    from app.services.record_explanations.lifecycle import load_request
    from tests.key_change_helpers import change_family_keys

    ctx, uid, ref = await _setup(client, kind=kind)
    async with db.SessionLocal() as session:
        row, sources, _ = await _persist(session, ctx, uid, ref)
        before = row.request_ciphertext, row.payload_ciphertext
        await change_family_keys(session, UUID(ctx[1]), Principal.user(str(uid)))
        await session.commit()
        # The rotation's custody preflight ends the caller's idle transaction (a rollback),
        # which expires rows loaded before it: reload before reading attributes.
        await session.refresh(row)
        out = await _read(session, ctx, uid, row.id)
        assert out.state == "basic"
        assert out.result.sources[0].revision == sources[0].revision
        envelope = await load_request(session, row, Principal.user(str(uid)))
        assert envelope.revisions[0].revision == sources[0].revision
        await session.refresh(row, ["request_ciphertext", "payload_ciphertext"])
        assert row.request_ciphertext != before[0] and row.payload_ciphertext != before[1]


@pytest.mark.parametrize("change", ["metadata", "lab_child", "delete", "privacy"])
async def test_current_reads_suppress_changed_deleted_or_private_sources(client, change):
    ctx, uid, ref = await _setup(client, kind="lab_panel" if change == "lab_child" else "record")
    async with db.SessionLocal() as session:
        row, _, _ = await _persist(session, ctx, uid, ref)
        assert (await _read(session, ctx, uid, row.id)).result is not None
        # SQLAlchemy's identity map is weak: keep a strong reference to actually test it.
        cached_source = (
            await session.scalar(select(LabResult).where(LabResult.panel_id == ref.id).limit(1))
            if change == "lab_child"
            else await session.get(MedicalRecord, ref.id)
        )
        assert cached_source is not None
        async with db.SessionLocal() as writer:
            if change == "lab_child":
                await writer.execute(
                    update(LabResult)
                    .where(LabResult.panel_id == ref.id)
                    .values(collected_on=date(2021, 1, 1))
                )
            elif change == "delete":
                await writer.execute(delete(MedicalRecord).where(MedicalRecord.id == ref.id))
            elif change == "privacy":
                await writer.execute(
                    update(MedicalRecord)
                    .where(MedicalRecord.id == ref.id)
                    .values(exclude_from_processing=True)
                )
            else:
                await writer.execute(
                    update(MedicalRecord)
                    .where(MedicalRecord.id == ref.id)
                    .values(occurred_on=date(2021, 1, 1))
                )
            await writer.commit()
        out = await _read(session, ctx, uid, row.id)
        assert out.state == "stale" and out.result is None
        assert out.reason.value in {"source_changed", "excluded_from_processing"}


async def test_queued_request_rejects_sources_changed_after_acceptance(client):
    from app.services.record_explanations.lifecycle import load_request, reload_request_sources

    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:
        row, _, _ = await _persist(session, ctx, uid, ref, state="queued")
        envelope = await load_request(session, row, Principal.user(str(uid)))
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == ref.id)
            .values(occurred_on=date(2022, 1, 1))
        )
        await session.commit()
        with pytest.raises(ExplanationUnavailable, match="source_changed"):
            await reload_request_sources(
                session, row, envelope, Principal.user(str(uid)), user_id=uid
            )
        assert (await _read(session, ctx, uid, row.id)).state == "stale"


@pytest.mark.parametrize(
    "gate", ["missing_flag", "disabled_flag", "inactive_user", "removed_reader", "domain_flag"]
)
async def test_current_reader_policy_is_rechecked_without_decrypting_result(client, gate):
    ctx, uid, ref = await _setup(client, kind="lab_panel")
    async with db.SessionLocal() as session:
        row, _, _ = await _persist(session, ctx, uid, ref)
        assert (await _read(session, ctx, uid, row.id)).result is not None
        async with db.SessionLocal() as writer:
            if gate == "missing_flag":
                await writer.execute(
                    delete(FeatureFlag).where(FeatureFlag.key == "record_explanations")
                )
            elif gate == "disabled_flag":
                await writer.execute(
                    update(FeatureFlag)
                    .where(FeatureFlag.key == "record_explanations")
                    .values(default_enabled=False)
                )
            elif gate == "inactive_user":
                await writer.execute(update(User).where(User.id == uid).values(is_active=False))
            elif gate == "removed_reader":
                await writer.execute(delete(Membership).where(Membership.user_id == uid))
            else:
                writer.add(FeatureFlag(key="labs", default_enabled=False))
            await writer.commit()
        if gate == "domain_flag":
            out = await _read(session, ctx, uid, row.id)
            assert out.result is None and out.state == "stale"
        else:
            with pytest.raises(ExplanationUnavailable, match="source_not_found"):
                await _read(session, ctx, uid, row.id)


async def test_requester_is_provenance_viewer_can_read_and_wrong_family_cannot(client):
    from app.models.record_explanation import RecordExplanation
    from app.services.record_explanations.lifecycle import read_explanation

    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:
        row, _, _ = await _persist(session, ctx, uid, ref)
        row.requested_by = None
        await session.execute(
            update(Membership).where(Membership.user_id == uid).values(role=Role.viewer)
        )
        await session.commit()
        assert (await _read(session, ctx, uid, row.id)).state == "basic"
        user = await session.get(User, uid)
        with pytest.raises(ExplanationUnavailable, match="source_not_found"):
            await read_explanation(
                session, uuid4(), row.id, CurrentUser(user, Principal.user(str(uid)))
            )
        assert (await session.get(RecordExplanation, row.id)).requested_by is None


async def test_invalidation_purges_all_dependencies_only_in_target_family_and_rolls_back(client):
    from app.models.record_explanation import RecordExplanation, RecordExplanationSource
    from app.services.record_explanations.lifecycle import invalidate_source

    ctx, uid, ref = await _setup(client)
    other = await _create(client, ctx[:3])
    related = SourceRef(kind="record", id=other["id"])
    wrong_family = uuid4()
    async with db.SessionLocal() as session:
        from app.security.locks import acquire_family_crypto_locks

        first, _, _ = await _persist(session, ctx, uid, ref)
        second, _, _ = await _persist(session, ctx, uid, related, related=[ref])
        independent, _, _ = await _persist(session, ctx, uid, related)
        ids = first.id, second.id, independent.id
        # Each _persist commits and ends its crypto lock set.
        await acquire_family_crypto_locks(session, [UUID(ctx[1]), wrong_family])
        await invalidate_source(session, wrong_family, ref)
        assert len((await session.scalars(select(RecordExplanation))).all()) == 3
        await invalidate_source(session, UUID(ctx[1]), ref)
        assert list((await session.scalars(select(RecordExplanation.id))).all()) == [ids[2]]
        assert len((await session.scalars(select(RecordExplanationSource))).all()) == 1
        await session.rollback()
        assert len((await session.scalars(select(RecordExplanation))).all()) == 3
        await invalidate_source(session, UUID(ctx[1]), ref)
        await session.commit()
        assert list((await session.scalars(select(RecordExplanation.id))).all()) == [ids[2]]


async def test_selection_lookup_rechecks_freshness_and_retains_failed_attempt_budget(client):
    from app.services.record_explanations.lifecycle import find_current_artifact

    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:
        row, _, _ = await _persist(session, ctx, uid, ref, state="failed")
        row.inference_attempts = 2
        await session.commit()
        current = CurrentUser(await session.get(User, uid), Principal.user(str(uid)))
        found = await find_current_artifact(session, UUID(ctx[1]), row.selection_key, current)
        assert found.id == row.id and found.state == "failed"
        assert row.inference_attempts == 2
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == ref.id)
            .values(occurred_on=date(2023, 1, 1))
        )
        await session.commit()
        assert (
            await find_current_artifact(session, UUID(ctx[1]), row.selection_key, current) is None
        )


async def test_raw_backup_restores_encrypted_artifacts_links_document_coverage_without_job_replay(
    client, db_session
):
    from app.backup.archive import create_backup_archive, restore_backup_archive
    from app.models.record_explanation import RecordExplanation, RecordExplanationSource
    from app.services.record_explanations.lifecycle import load_request

    ctx, uid, ref = await _setup(client)
    principal = Principal.user(str(uid))
    async with db.SessionLocal() as session:
        complete, _, _ = await _persist(session, ctx, uid, ref)
        queued, _, _ = await _persist(session, ctx, uid, ref, state="queued")
        working, _, _ = await _persist(session, ctx, uid, ref, state="working")
        doc = Document(
            id=uuid4(),
            family_id=UUID(ctx[1]),
            member_id=UUID(ctx[2]),
            filename="synthetic.txt",
            content_type="text/plain",
            size_bytes=6,
            document_type=DocumentType.other,
            parse_status=ParseStatus.parsed,
        )
        async with open_family_cipher(
            session, UUID(ctx[1]), principal, reason="seed coverage"
        ) as cipher:
            doc.content_ciphertext = cipher.encrypt(
                b"source", context=doc.aad_context("content_ciphertext")
            )
            doc.text_ciphertext = cipher.encrypt_str(
                "source", context=doc.aad_context("text_ciphertext")
            )
            doc.extraction_metadata_ciphertext = cipher.encrypt_str(
                '{"method":"native","completeness":"partial","pages_total":3,"pages_read":1}',
                context=doc.aad_context("extraction_metadata_ciphertext"),
            )
        session.add(doc)
        await session.commit()
        spool, _ = await create_backup_archive(session, UUID(ctx[1]), principal)
        blob = spool.read()
        spool.close()
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        tables = json.loads(archive.read("manifest.json"))["tables"]
        assert len(tables["record_explanations"]) == 3
        assert all("requested_by" not in row for row in tables["record_explanations"])
        assert "Exact body" not in json.dumps(tables)
    await restore_in_scope(
        restore_backup_archive, db_session, blob, ctx[3], Principal.worker("restore")
    )
    await db_session.commit()
    assert await replay_restored(db_session) == 1  # The restore/replay fence.
    rows = list((await db_session.scalars(select(RecordExplanation))).all())
    assert {row.id for row in rows} == {complete.id, queued.id, working.id}
    assert {row.id: row.state for row in rows} == {
        complete.id: "basic",
        queued.id: "stale",
        working.id: "stale",
    }
    assert all(row.requested_by is None for row in rows)
    assert len((await db_session.scalars(select(RecordExplanationSource))).all()) == 3
    for row in rows:
        assert (
            await load_request(db_session, row, Principal.worker("verify"))
        ).request.source == ref
        if row.id != complete.id:
            assert row.safe_reason == "cancelled"
    async with open_family_cipher(
        db_session,
        UUID(ctx[1]),
        Principal.worker("verify"),
        reason="restored coverage",
        for_write=False,
    ) as cipher:
        restored = await db_session.get(Document, doc.id)
        await db_session.refresh(restored, ["extraction_metadata_ciphertext"])
        metadata = json.loads(
            cipher.decrypt_str(
                restored.extraction_metadata_ciphertext,
                context=restored.aad_context("extraction_metadata_ciphertext"),
            )
        )
        assert metadata == {
            "method": "native",
            "completeness": "partial",
            "pages_total": 3,
            "pages_read": 1,
        }


async def test_retained_flag_identity_map_cannot_override_current_policy(client):
    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:
        row, _, _ = await _persist(session, ctx, uid, ref)
        flag = await session.scalar(
            select(FeatureFlag).where(FeatureFlag.key == "record_explanations")
        )
        assert flag.default_enabled is True
        async with db.SessionLocal() as writer:
            await writer.execute(
                update(FeatureFlag).where(FeatureFlag.id == flag.id).values(default_enabled=False)
            )
            await writer.commit()
        with pytest.raises(ExplanationUnavailable, match="source_not_found"):
            await _read(session, ctx, uid, row.id)


async def test_unselected_related_source_revision_is_still_bound(client):
    from app.services.record_explanations.lifecycle import create_artifact, store_result

    ctx, uid, ref = await _setup(client)
    other = await _create(client, ctx[:3])
    related = SourceRef(kind="record", id=other["id"])
    async with db.SessionLocal() as session:
        principal = Principal.user(str(uid))
        await lock_source_egress_families(session, family_id=UUID(ctx[1]), sources=())
        sources = [
            await load_source(session, UUID(ctx[1]), r, principal, user_id=uid)
            for r in [ref, related]
        ]
        blocks = [sources[0].blocks[0]]
        req = ExplanationCreate(
            source=ref, related_sources=[related], block_ids=[b.id for b in blocks]
        )
        row = await create_artifact(
            session, UUID(ctx[1]), req, sources, blocks, principal, requested_by=uid
        )
        await store_result(session, row, basic_result(sources, blocks, now=NOW), principal)
        await session.commit()
        assert len((await _read(session, ctx, uid, row.id)).result.sources) == 1
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == related.id)
            .values(occurred_on=date(2023, 1, 1))
        )
        await session.commit()
        assert (await _read(session, ctx, uid, row.id)).result is None


async def test_version_changes_invalidate_cache_without_including_content_in_key(client):
    from dataclasses import replace

    from app.services.record_explanations.lifecycle import current_versions, selection_key

    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:
        row, sources, blocks = await _persist(session, ctx, uid, ref)
        req = ExplanationCreate(source=ref)
        assert (
            selection_key(
                req,
                sources,
                blocks,
                versions=replace(current_versions(), evidence_builder_version="next"),
            )
            != row.selection_key
        )
        row.evidence_builder_version = "old"
        await session.commit()
        out = await _read(session, ctx, uid, row.id)
        assert out.state == "stale" and out.result is None


async def test_duplicate_or_forged_blocks_are_rejected_at_persistence_boundary(client):
    from app.services.record_explanations.lifecycle import create_artifact

    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:
        principal = Principal.user(str(uid))
        snapshot = await load_source(session, UUID(ctx[1]), ref, principal, user_id=uid)
        req = ExplanationCreate(source=ref)
        for blocks in [
            snapshot.blocks + [snapshot.blocks[0]],
            [snapshot.blocks[0].model_copy(update={"text": "injected"}), *snapshot.blocks[1:]],
        ]:
            with pytest.raises(ExplanationUnavailable, match="invalid_selection"):
                await create_artifact(
                    session, UUID(ctx[1]), req, [snapshot], blocks, principal, requested_by=uid
                )


async def test_saved_request_without_legacy_mode_defaults_auto(client):
    from app.services.record_explanations.lifecycle import load_request

    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:
        row, _, _ = await _persist(session, ctx, uid, ref, state="queued")
        async with open_family_cipher(
            session, row.family_id, Principal.user(str(uid)), reason="legacy mode fixture"
        ) as cipher:
            payload = json.loads(
                cipher.decrypt_str(
                    row.request_ciphertext, context=row.aad_context("request_ciphertext")
                )
            )
            del payload["request"]["mode"]
            row.request_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=row.aad_context("request_ciphertext")
            )
        await session.commit()
        assert (await load_request(session, row, Principal.user(str(uid)))).request.mode == "auto"


pytestmark = pytest.mark.usefixtures("host_restore_runner")
