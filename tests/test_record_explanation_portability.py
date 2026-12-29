"""Portable derived artifacts preserve dependencies, provenance and historical access."""

import io
import json
import zipfile
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

import app.db as db
from app.export.portable import build_portable_archive, import_portable_archive
from app.models.record_explanation import RecordExplanation, RecordExplanationSource
from app.schemas.record_explanations import SourceRef
from app.security.field_aad import field_aad
from app.security.principal import Principal
from app.services.record_explanations.lifecycle import load_request
from app.tasks import InlineDispatcher
from tests.quota_cases import family_owner
from tests.restore_helpers import restore_in_scope
from tests.test_ai_sidecar_credentials import SERVICE_HEADERS, SERVICE_TOKEN
from tests.test_record_explanation_lifecycle import _persist, _setup
from tests.test_record_explanation_sources import _create
from tests.test_scaling_backup import _auth, _ctx


async def _archive(session, family, principal, **kwargs):
    spool, _ = await build_portable_archive(session, UUID(family), principal, **kwargs)
    try:
        return spool.read()
    finally:
        spool.close()


def _dataset(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        return json.loads(z.read("data/record_explanations.json"))


async def test_four_source_roundtrip_discovers_skipped_document_history(client):
    ctx, uid, ref = await _setup(client, kind="document")
    related = []
    for kind in ("record", "supplement", "lab_panel"):
        changes = (
            {"record_type": "condition", "body": f"Literal UUID {ref.id} is clinical text"}
            if kind == "record"
            else {"document_id": str(ref.id)}
            if kind == "lab_panel"
            else {"kind": "medication"}
        )
        item = await _create(client, ctx[:3], kind, **changes)
        related.append(SourceRef(kind=kind, id=item["id"]))
    target = await _ctx(client, f"target-{uuid4()}@example.com")
    principal = Principal.worker("portable-test")
    async with db.SessionLocal() as session:
        row, _, _ = await _persist(session, ctx, uid, ref, related=related)
        blob = await _archive(session, ctx[1], Principal.user(str(uid)))
        payload = _dataset(blob)
        assert len(payload) == 1
        envelope = payload[0]
        assert envelope["disposition"] == "source_current_basic"
        assert envelope["origin"]["artifact_id"] == str(row.id)
        await import_portable_archive(
            session,
            UUID(target[1]),
            blob,
            principal,
            dispatcher=InlineDispatcher(),
            actor_user_id=await family_owner(UUID(target[1])),
        )
        await session.commit()
        imported = await session.scalar(
            select(RecordExplanation).where(RecordExplanation.family_id == UUID(target[1]))
        )
        assert imported.state == "historical" and imported.id != row.id
        saved = await load_request(session, imported, principal)
        assert saved.request.source.id != ref.id
        assert saved.portable_origin.artifact_id == row.id
        assert saved.portable_origin.family_id == UUID(ctx[1])
        links = (
            await session.scalars(
                select(RecordExplanationSource)
                .where(RecordExplanationSource.explanation_id == imported.id)
                .order_by(RecordExplanationSource.ordinal)
            )
        ).all()
        assert [link.source_id for link in links] == [r.source.id for r in saved.revisions]
        imported_id, document_id = imported.id, saved.request.source.id
    base = f"/families/{target[1]}/record-explanations"
    preview = await client.get(f"{base}/sources/document/{document_id}", headers=_auth(target[0]))
    assert preview.status_code == 200, preview.text
    assert preview.json()["source"] is None
    assert preview.json()["latest_result_id"] is None
    assert preview.json()["latest_historical_result_id"] == str(imported_id)
    response = await client.get(f"{base}/{imported_id}", headers=_auth(target[0]))
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["historical"] is True
    assert len(result["sources"]) == 4
    for snapshot in result["sources"]:
        assert snapshot["family_id"] == target[1]
        assert snapshot["canonical"]["id"] == snapshot["source"]["id"]
        for block in snapshot["blocks"]:
            assert block["id"].startswith(
                f"{snapshot['source']['kind']}:{snapshot['source']['id']}/"
            )
    condition = next(s for s in result["sources"] if s["source"]["kind"] == "record")
    assert condition["canonical"]["body"] == f"Literal UUID {ref.id} is clinical text"
    assert any(
        b["text"] == f"body: Literal UUID {ref.id} is clinical text" for b in condition["blocks"]
    )
    old_lab = next(s for s in envelope["result"]["sources"] if s["source"]["kind"] == "lab_panel")
    new_lab = next(s for s in result["sources"] if s["source"]["kind"] == "lab_panel")
    assert new_lab["canonical"]["document_id"] == str(document_id)
    assert {r["id"] for r in old_lab["canonical"]["results"]}.isdisjoint(
        r["id"] for r in new_lab["canonical"]["results"]
    )
    assert [b["field_path"] for b in old_lab["blocks"]] == [
        b["field_path"] for b in new_lab["blocks"]
    ]


@pytest.mark.parametrize(
    "identity, expected",
    [
        ("a" * 64, "source_current_generation_identity_matched"),
        (None, "generation_verification_unavailable"),
        ("b" * 64, None),
    ],
)
async def test_generated_export_identity_is_projection_only(
    client, monkeypatch, identity, expected
):
    from app.services.record_explanations import generation

    ctx, uid, ref = await _setup(client)
    calls = []

    async def identify(provider):
        calls.append(provider)
        return identity

    monkeypatch.setattr(generation, "resolve_generation_identity", identify, raising=False)
    async with db.SessionLocal() as session:
        row, _, _ = await _persist(session, ctx, uid, ref, state="ready")
        before = row.state, row.payload_ciphertext, row.inference_attempts

        commits = []
        original_commit = session.commit

        async def commit_read():
            # End clean discovery before external identity/render work.
            assert not (session.new or session.dirty or session.deleted)
            assert not session.info.get("family_crypto_locks")
            commits.append(True)
            await original_commit()

        monkeypatch.setattr(session, "commit", commit_read)
        blob = await _archive(session, ctx[1], Principal.user(str(uid)))
        assert commits == [True, True]
        assert calls == [{"provider": None, "base_url": None, "model": None}]
        rows = _dataset(blob)
        assert len(rows) == (1 if expected else 0)
        if expected:
            assert rows[0]["disposition"] == expected
            assert rows[0]["result"]["historical"] is (identity is None)
        assert (row.state, row.payload_ciphertext, row.inference_attempts) == before
        if identity is None:
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                assert json.loads(z.read("manifest.json"))["explanation_notices"] == {
                    "generation_verification_unavailable": 1
                }
                assert "Model configuration was not checked" in z.read("README.md").decode()


async def test_identity_route_is_source_free_and_never_prepares_model(monkeypatch):
    import httpx

    from ai import main
    from ai import record_explanations as sidecar

    def never(*args, **kwargs):
        raise AssertionError("identity must not prepare model or tokenizer")

    monkeypatch.setattr(sidecar, "_prepare", never)
    monkeypatch.setattr(sidecar, "_load_tokenizer", never)
    monkeypatch.setattr(main, "SERVICE_TOKEN", SERVICE_TOKEN)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app),
        base_url="http://sidecar",
        headers=SERVICE_HEADERS,
    ) as client:
        response = await client.post("/explain-record/identity", json={"model": "synthetic"})
        assert response.status_code == 200
        assert len(response.json()["configuration_id"]) == 64
        for key in ("blocks", "sources", "family_id", "patient"):
            rejected = await client.post("/explain-record/identity", json={key: "private sentinel"})
            assert rejected.status_code == 422
            assert "sentinel" not in rejected.text


async def test_zero_selected_dependency_still_authorizes_and_origin_survives_reexport(
    client, monkeypatch
):
    from sqlalchemy import update

    from app.models.record import MedicalRecord
    from app.services.record_explanations import generation
    from app.services.record_explanations.sources import load_source

    ctx, uid, ref = await _setup(client)
    other = await _create(client, ctx[:3])
    related = SourceRef(kind="record", id=other["id"])
    target = await _ctx(client, f"target-{uuid4()}@example.com")
    principal = Principal.worker("archive")

    async def no_identity(provider):
        return None

    monkeypatch.setattr(generation, "resolve_generation_identity", no_identity)
    async with db.SessionLocal() as session:
        source = await load_source(session, UUID(ctx[1]), ref, principal, user_id=uid)
        row, _, _ = await _persist(
            session,
            ctx,
            uid,
            ref,
            state="ready",
            related=[related],
            block_ids=[source.blocks[0].id],
        )
        blob = await _archive(session, ctx[1], Principal.user(str(uid)))
        original = _dataset(blob)[0]
        assert len(original["links"]) == 2 and len(original["result"]["sources"]) == 1
        await import_portable_archive(
            session,
            UUID(target[1]),
            blob,
            principal,
            dispatcher=InlineDispatcher(),
            actor_user_id=await family_owner(UUID(target[1])),
        )
        await session.commit()
        imported = await session.scalar(
            select(RecordExplanation).where(RecordExplanation.family_id == UUID(target[1]))
        )
        saved = await load_request(session, imported, principal)
        assert len(saved.revisions) == 2

        def never(*args):
            raise AssertionError("re-exported history must never ask for current identity")

        monkeypatch.setattr(generation, "resolve_generation_identity", never)
        # End the locked request-read before preparing the next export.
        await session.commit()
        target_uid = (await client.get("/me", headers=_auth(target[0]))).json()["id"]
        reexport = _dataset(await _archive(session, target[1], Principal.user(target_uid)))[0]
        assert reexport["disposition"] == "historical_retained"
        assert reexport["origin"] == original["origin"]
        assert reexport["result"]["provenance"] == original["result"]["provenance"]
        assert reexport["result"]["generated_at"] == original["result"]["generated_at"]
        assert reexport["origin"]["disposition"] == "generation_verification_unavailable"
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == saved.request.related_sources[0].id)
            .values(exclude_from_processing=True)
        )
        await session.commit()
        imported_id = imported.id
    denied = await client.get(
        f"/families/{target[1]}/record-explanations/{imported_id}", headers=_auth(target[0])
    )
    assert denied.status_code == 422 and denied.json()["detail"] == "excluded_from_processing"


@pytest.mark.parametrize(
    "change", ["private", "stale", "failed", "member", "cross_family", "revision"]
)
async def test_export_policy_filters_derived_copy_without_losing_original(client, change):
    from sqlalchemy import update

    from app.models.record import MedicalRecord

    ctx, uid, ref = await _setup(client)
    foreign = (
        await _ctx(client, f"foreign-{uuid4()}@example.com") if change == "cross_family" else None
    )
    async with db.SessionLocal() as session:
        row, _, _ = await _persist(session, ctx, uid, ref)
        kwargs = {}
        if change == "private":
            await session.execute(
                update(MedicalRecord)
                .where(MedicalRecord.id == ref.id)
                .values(exclude_from_processing=True)
            )
        elif change == "revision":
            await session.execute(
                update(MedicalRecord).where(MedicalRecord.id == ref.id).values(content_version=99)
            )
        elif change in {"stale", "failed"}:
            row.state = change
        elif change == "cross_family":
            link = await session.scalar(
                select(RecordExplanationSource).where(
                    RecordExplanationSource.explanation_id == row.id
                )
            )
            link.family_id = UUID(foreign[1])
        else:
            kwargs["member_ids"] = {uuid4()}
        # Source policy edits belong to a completed producer transaction.
        await session.commit()
        blob = await _archive(session, ctx[1], Principal.user(str(uid)), **kwargs)
        assert _dataset(blob) == []
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            assert len(json.loads(z.read("data/records.json"))) == (0 if change == "member" else 1)


def _rewrite(blob, mutate):
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as source, zipfile.ZipFile(output, "w") as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "data/record_explanations.json":
                rows = json.loads(data)
                mutate(rows[0])
                data = json.dumps(rows).encode()
            target.writestr(info.filename, data)
    return output.getvalue()


@pytest.mark.parametrize(
    "mutation",
    [
        lambda e: e["result"].update(
            statements=[
                {
                    "section": "connections",
                    "text": "One source only",
                    "evidence_ids": [e["request"]["selected_block_ids"][0]],
                }
            ]
        ),
        lambda e: e.update(schema_version=2),
        lambda e: e["result"].update(schema_version=2),
        lambda e: e["links"][0]["source"].update(kind="explanation"),
        lambda e: e["links"][0].update(ordinal=2),
        lambda e: e["origin"]["sources"][0].update(ordinal=2),
        lambda e: e["result"]["sources"][0]["canonical"].update(body="x" * 512_000),
        lambda e: e["result"].update(
            statements=[
                {
                    "section": "summary",
                    "text": "<script>alert(1)</script>",
                    "evidence_ids": [e["request"]["selected_block_ids"][0]],
                }
            ]
        ),
        lambda e: e["result"]["provenance"].update(model="x" * 201),
        lambda e: e["result"]["sources"][0]["canonical"].update(id=str(uuid4())),
    ],
)
async def test_invalid_import_is_rejected_before_any_destination_rows(
    client, monkeypatch, mutation
):
    from app.models.family import FamilyMember
    from app.services.record_explanations import generation

    async def identity(provider):
        return "a" * 64

    monkeypatch.setattr(generation, "resolve_generation_identity", identity)
    ctx, uid, ref = await _setup(client)
    target = await _ctx(client, f"target-{uuid4()}@example.com")
    principal = Principal.worker("archive")
    async with db.SessionLocal() as session:
        await _persist(session, ctx, uid, ref, state="ready")
        blob = _rewrite(await _archive(session, ctx[1], Principal.user(str(uid))), mutation)
        before = list((await session.scalars(select(FamilyMember.id))).all())
        with pytest.raises(ValueError):
            await import_portable_archive(
                session,
                UUID(target[1]),
                blob,
                principal,
                dispatcher=InlineDispatcher(),
                actor_user_id=await family_owner(UUID(target[1])),
            )
        assert list((await session.scalars(select(FamilyMember.id))).all()) == before
        assert not session.new


async def test_identity_deadline_includes_dns_and_rejects_unexpected_response(monkeypatch):
    import asyncio
    import time

    from app.services.record_explanations import generation

    async def slow(*args):
        await asyncio.sleep(10)

    monkeypatch.setattr(generation, "resolve_destination", slow)
    start = time.monotonic()
    assert await generation.resolve_generation_identity({}) is None
    assert time.monotonic() - start < 2.5

    async def target(*args):
        return object()

    async def malformed(*args, **kwargs):
        return {"configuration_id": "a" * 64, "patient": "not permitted"}

    monkeypatch.setattr(generation, "resolve_destination", target)
    monkeypatch.setattr(generation, "post_json", malformed)
    assert await generation.resolve_generation_identity({}) is None


def test_private_viewer_schema_is_generated_from_archive_contract():
    from pathlib import Path

    from app.export.record_explanations import PortableExplanationEnvelopeV1

    assert (
        json.loads(Path("viewer/src/data/portableExplanation.schema.json").read_text())
        == PortableExplanationEnvelopeV1.model_json_schema()
    )


async def test_local_settings_drift_is_unverified_and_basic_needs_no_identity(client, monkeypatch):
    from app.models.instance_setting import InstanceSetting
    from app.services.record_explanations import generation

    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:

        async def never(provider):
            raise AssertionError("basic export should not request identity")

        monkeypatch.setattr(generation, "resolve_generation_identity", never)
        row, _, _ = await _persist(session, ctx, uid, ref)
        assert (
            _dataset(await _archive(session, ctx[1], Principal.user(str(uid))))[0]["disposition"]
            == "source_current_basic"
        )
        row, _, _ = await _persist(session, ctx, uid, ref, state="ready")

        async def drift(provider):
            session.add(InstanceSetting(key="ai_chat", value={"model": "changed"}))
            await session.flush()
            return "a" * 64

        monkeypatch.setattr(generation, "resolve_generation_identity", drift)
        rows = _dataset(await _archive(session, ctx[1], Principal.user(str(uid))))
        assert (
            next(e for e in rows if e["id"] == str(row.id))["disposition"]
            == "generation_verification_unavailable"
        )


@pytest.mark.pg
async def test_pg_atomic_moveout_preserves_unverified_copy_and_never_indexes_it(
    pg_client, monkeypatch
):
    from app.models.embedding import RecordChunk
    from app.models.family import Family
    from app.models.feature_flag import FeatureFlag
    from app.models.record import MedicalRecord
    from app.models.user import User
    from app.rag import indexer
    from app.rag.structured import gather_structured_context
    from app.security.boundary import open_family_cipher
    from app.services import moveout
    from app.services.record_explanations import generation

    ctx = await _ctx(pg_client, f"portable-pg-{uuid4()}@example.com")
    uid = UUID((await pg_client.get("/me", headers=_auth(ctx[0]))).json()["id"])
    original = await _create(pg_client, ctx[:3])
    ref = SourceRef(kind="record", id=original["id"])
    target = await _ctx(pg_client, f"graduate-{uuid4()}@example.com")
    target_uid = UUID((await pg_client.get("/me", headers=_auth(target[0]))).json()["id"])
    principal = Principal.worker("moveout-test")
    archives = []
    actual_build = moveout.build_portable_archive

    async def build(*args, **kwargs):
        spool, filename = await actual_build(*args, **kwargs)
        blob = spool.read()
        spool.seek(0)
        archives.append(blob)
        return spool, filename

    monkeypatch.setattr(moveout, "build_portable_archive", build)
    async with db.SessionLocal() as session:
        flag = await session.scalar(
            select(FeatureFlag).where(FeatureFlag.key == "record_explanations")
        )
        flag.default_enabled = True
        row, _, _ = await _persist(session, ctx, uid, ref, state="ready")
        original_id = row.id

        async def unavailable(provider):
            assert session.in_transaction()
            return None

        monkeypatch.setattr(generation, "resolve_generation_identity", unavailable)
        await session.commit()

        async def lock_source(new_family_id):
            for family_id in sorted({UUID(ctx[1]), new_family_id}):
                await moveout.acquire_family_crypto_lock(session, family_id, blocking=True)

        before_families = set((await session.scalars(select(Family.id))).all())
        actual_import = moveout.apply_portable_import

        async def failing_import(*args, **kwargs):
            await actual_import(*args, **kwargs)
            raise ValueError("synthetic after-import failure")

        monkeypatch.setattr(moveout, "apply_portable_import", failing_import)
        with pytest.raises(ValueError, match="after-import"):
            async with moveout.prepare_move_out(
                session,
                family_id=UUID(ctx[1]),
                member_id=UUID(ctx[2]),
                principal=principal,
                lock_families=lock_source,
            ) as prepared:
                # Preparation rolls back discovery; graduation creates its user after it.
                user = await session.get(User, target_uid, populate_existing=True)
                await moveout.move_out_member(
                    session,
                    family_id=UUID(ctx[1]),
                    member_id=UUID(ctx[2]),
                    principal=principal,
                    actor_id=str(uid),
                    dispatcher=InlineDispatcher(),
                    target_user=user,
                    create_connection=False,
                    retention="placeholder",
                    prepared=prepared,
                )
        await session.rollback()
        assert set((await session.scalars(select(Family.id))).all()) == before_families
        assert await session.get(MedicalRecord, ref.id) is not None
        assert (await session.get(RecordExplanation, original_id)).state == "ready"
        monkeypatch.setattr(moveout, "apply_portable_import", actual_import)
        async with moveout.prepare_move_out(
            session,
            family_id=UUID(ctx[1]),
            member_id=UUID(ctx[2]),
            principal=principal,
            lock_families=lock_source,
        ) as prepared:
            user = await session.get(User, target_uid, populate_existing=True)
            outcome = await moveout.move_out_member(
                session,
                family_id=UUID(ctx[1]),
                member_id=UUID(ctx[2]),
                principal=principal,
                actor_id=str(uid),
                dispatcher=InlineDispatcher(),
                target_user=user,
                create_connection=False,
                retention="full_copy",
                prepared=prepared,
            )
        # As the move-out endpoint does: the copy is synchronous, and the placeholder
        # purge is a person erasure request queued in the same transaction.
        from app.services.erasure.cut import cut_person
        from app.services.erasure.engine import run_due_erasures

        await cut_person(
            session,
            UUID(ctx[1]),
            member_id=UUID(ctx[2]),
            stays="placeholder",
            new_owner_user_id=None,
            via="owner",
            actor_id=str(uid),
            detach=False,
        )
        async with db.SessionLocal() as observer:
            assert await observer.get(Family, outcome.new_family_id) is None
            assert await observer.get(MedicalRecord, ref.id) is not None
        await session.commit()
        assert outcome.imported_counts["record_explanations"] == 1
        assert await run_due_erasures() >= 1
        session.expire_all()
        assert await session.get(MedicalRecord, ref.id) is None
        imported = await session.scalar(
            select(RecordExplanation).where(RecordExplanation.family_id == outcome.new_family_id)
        )
        assert imported.state == "historical"
        # The person's own device takes up the new family's keys with its first request.
        await pg_client.get(f"/families/{outcome.new_family_id}/members", headers=_auth(target[0]))
        saved = await load_request(session, imported, principal)
        assert saved.portable_origin.disposition == "generation_verification_unavailable"
        assert _dataset(archives[-1])[0]["result"]["historical"] is True
        with zipfile.ZipFile(io.BytesIO(archives[-1])) as z:
            assert (
                json.loads(z.read("manifest.json"))["explanation_notices"][
                    "generation_verification_unavailable"
                ]
                == 1
            )
        # Store a synthetic derived-only sentinel in the already imported result, then run
        # both actual retrieval paths. It must never become patient evidence.
        await session.commit()  # End the read: the write below takes the writer's lock.
        await session.refresh(imported, ["payload_ciphertext"])
        async with open_family_cipher(
            session, outcome.new_family_id, principal, reason="derived-only sentinel fixture"
        ) as cipher:
            result = json.loads(
                cipher.decrypt_str(
                    imported.payload_ciphertext, context=imported.aad_context("payload_ciphertext")
                )
            )
            result["statements"] = [
                {
                    "section": "summary",
                    "text": "DERIVED_ONLY_SENTINEL",
                    "evidence_ids": saved.selected_block_ids[:1],
                }
            ]
            imported.payload_ciphertext = cipher.encrypt_str(
                json.dumps(result), context=imported.aad_context("payload_ciphertext")
            )
        await session.commit()
        await indexer.reindex_family(session, outcome.new_family_id)
        chunks = (
            await session.scalars(
                select(RecordChunk).where(RecordChunk.family_id == outcome.new_family_id)
            )
        ).all()
        assert chunks
        async with open_family_cipher(
            session, outcome.new_family_id, principal, reason="verify indexed originals"
        ) as cipher:
            for chunk in chunks:
                assert "DERIVED_ONLY_SENTINEL" not in cipher.decrypt_str(
                    chunk.chunk_ciphertext,
                    context=field_aad("record", chunk.record_id, "chunk_ciphertext"),
                )
        structured = await gather_structured_context(
            session,
            outcome.new_family_id,
            principal,
            user_id=target_uid,
            member_id=imported.member_id,
        )
        assert "DERIVED_ONLY_SENTINEL" not in str(structured)
        assert str(imported.id) not in str(structured)


async def test_imported_history_cannot_satisfy_explicit_basic_creation(client, monkeypatch):
    from app.services.record_explanations import generation

    ctx, uid, ref = await _setup(client)
    target = await _ctx(client, f"target-basic-{uuid4()}@example.com")
    principal = Principal.worker("archive")

    async def never(*args, **kwargs):
        raise AssertionError("explicit basic must not infer or resolve identity")

    monkeypatch.setattr(generation, "resolve_generation_identity", never)
    monkeypatch.setattr(generation, "resolve_generation_context", never)
    monkeypatch.setattr(generation, "generate_explanation", never, raising=False)
    async with db.SessionLocal() as session:
        await _persist(session, ctx, uid, ref)
        await import_portable_archive(
            session,
            UUID(target[1]),
            await _archive(session, ctx[1], Principal.user(str(uid))),
            principal,
            dispatcher=InlineDispatcher(),
            actor_user_id=uid,
        )
        await session.commit()
        imported = await session.scalar(
            select(RecordExplanation).where(RecordExplanation.family_id == UUID(target[1]))
        )
        saved = await load_request(session, imported, principal)
        historical_id = imported.id
        new_ref = saved.request.source.model_dump(mode="json")
    base = f"/families/{target[1]}/record-explanations"
    response = await client.post(
        base, headers=_auth(target[0]), json={"source": new_ref, "mode": "basic"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "basic"
    assert response.json()["id"] != str(historical_id)
    assert response.json()["result"]["historical"] is False
    history = await client.get(f"{base}/{historical_id}", headers=_auth(target[0]))
    assert history.json()["state"] == "historical"


async def test_raw_backup_restores_every_state_and_cancels_active_jobs(client, db_session):
    from app.backup.archive import create_backup_archive, restore_backup_archive

    ctx, uid, ref = await _setup(client)
    target = await _ctx(client, f"raw-{uuid4()}@example.com")
    target_uid = UUID((await client.get("/me", headers=_auth(target[0]))).json()["id"])
    principal = Principal.worker("archive")
    before = {}
    async with db.SessionLocal() as session:
        await _persist(session, ctx, uid, ref)
        await import_portable_archive(
            session,
            UUID(target[1]),
            await _archive(session, ctx[1], Principal.user(str(uid))),
            principal,
            dispatcher=InlineDispatcher(),
            actor_user_id=uid,
        )
        await session.commit()
        historical = await session.scalar(
            select(RecordExplanation).where(RecordExplanation.family_id == UUID(target[1]))
        )
        saved = await load_request(session, historical, principal)
        for state in ("queued", "working", "ready", "basic", "stale", "failed"):
            row, _, _ = await _persist(
                session, target, target_uid, saved.request.source, state=state
            )
            if state in {"queued", "working"}:
                row.payload_ciphertext = b"must be cleared, never resumed"
        await session.commit()
        rows = (
            await session.scalars(
                select(RecordExplanation).where(RecordExplanation.family_id == UUID(target[1]))
            )
        ).all()
        for row in rows:
            await session.refresh(row, ["payload_ciphertext", "request_ciphertext"])
            before[row.id] = (row.state, row.payload_ciphertext, row.request_ciphertext)
        spool, _ = await create_backup_archive(session, UUID(target[1]), principal)
        blob = spool.read()
        spool.close()
    await restore_in_scope(restore_backup_archive, db_session, blob, target[3], principal)
    await db_session.commit()
    rows = (await db_session.scalars(select(RecordExplanation))).all()
    assert len(rows) == 7
    assert len((await db_session.scalars(select(RecordExplanationSource))).all()) == 7
    for row in rows:
        await db_session.refresh(row, ["payload_ciphertext", "request_ciphertext"])
        state, payload, request = before[row.id]
        assert row.request_ciphertext == request
        assert row.requested_by is None
        if state in {"queued", "working"}:
            assert row.state == "stale" and row.safe_reason == "cancelled"
            assert row.payload_ciphertext is None
        else:
            assert row.state == state and row.payload_ciphertext == payload


@pytest.mark.parametrize(
    "change", ["total_text", "duplicate_selected", "unselected_canonical", "canonical_identity"]
)
async def test_import_selection_and_canonical_bounds(client, change):
    from app.services.record_explanations.sources import load_source

    ctx, uid, ref = await _setup(client)
    other = await _create(client, ctx[:3])
    principal = Principal.worker("archive")
    async with db.SessionLocal() as session:
        snapshot = await load_source(session, UUID(ctx[1]), ref, principal, user_id=uid)
        await _persist(session, ctx, uid, ref, block_ids=[snapshot.blocks[0].id])
        blob = await _archive(session, ctx[1], Principal.user(str(uid)))

        def mutate(e):
            if change == "total_text":
                # Two individually legal blocks must still fail the aggregate budget.
                first = e["result"]["sources"][0]["blocks"][0]
                first["text"] = "x" * 12_001
                second = dict(first, id=first["id"] + "-second")
                e["result"]["sources"][0]["blocks"].append(second)
                e["request"]["selected_block_ids"].append(second["id"])
                e["request"]["request"]["block_ids"].append(second["id"])
            elif change == "duplicate_selected":
                e["request"]["selected_block_ids"].append(e["request"]["selected_block_ids"][0])
            elif change == "unselected_canonical":
                e["result"]["sources"][0]["canonical"] = {"body": "Not selected source data"}
            else:
                e["result"]["sources"][0]["canonical"] = {"id": other["id"]}

        with pytest.raises(ValueError):
            await import_portable_archive(
                session,
                UUID(ctx[1]),
                _rewrite(blob, mutate),
                principal,
                dispatcher=InlineDispatcher(),
                actor_user_id=await family_owner(UUID(ctx[1])),
            )


async def test_settings_are_rechecked_when_collection_consumes_preflight(client, monkeypatch):
    from app.export import portable
    from app.models.instance_setting import InstanceSetting
    from app.services.record_explanations import generation

    ctx, uid, ref = await _setup(client)

    async def identity(provider):
        return "a" * 64

    monkeypatch.setattr(generation, "resolve_generation_identity", identity)
    collect = portable._collect

    async def drift(session, *args, **kwargs):
        session.add(InstanceSetting(key="ai_chat", value={"model": "new-setting-after-preflight"}))
        await session.flush()
        return await collect(session, *args, **kwargs)

    monkeypatch.setattr(portable, "_collect", drift)
    async with db.SessionLocal() as session:
        await _persist(session, ctx, uid, ref, state="ready")
        rows = _dataset(await _archive(session, ctx[1], Principal.user(str(uid))))
        assert rows[0]["disposition"] == "generation_verification_unavailable"


async def test_missing_original_file_rejects_dependency_before_writes(client):
    from app.models.family import FamilyMember

    ctx, uid, ref = await _setup(client, kind="document")
    principal = Principal.worker("archive")
    async with db.SessionLocal() as session:
        await _persist(session, ctx, uid, ref)
        blob = await _archive(session, ctx[1], Principal.user(str(uid)))
        output = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(blob)) as source, zipfile.ZipFile(output, "w") as target:
            for item in source.infolist():
                if not item.filename.startswith("documents/"):
                    target.writestr(item.filename, source.read(item.filename))
        before = set((await session.scalars(select(FamilyMember.id))).all())
        with pytest.raises(ValueError):
            await import_portable_archive(
                session,
                UUID(ctx[1]),
                output.getvalue(),
                principal,
                dispatcher=InlineDispatcher(),
                actor_user_id=await family_owner(UUID(ctx[1])),
            )
        assert set((await session.scalars(select(FamilyMember.id))).all()) == before
        assert not session.new


async def test_late_remap_failure_rolls_back_canonical_rows_and_document_bytes(client, monkeypatch):
    from app.export import record_explanations
    from app.models.document import Document
    from app.models.family import FamilyMember

    ctx, uid, ref = await _setup(client, kind="document")
    principal = Principal.worker("archive")
    async with db.SessionLocal() as session:
        await _persist(session, ctx, uid, ref)
        blob = await _archive(session, ctx[1], Principal.user(str(uid)))
        before_members = set((await session.scalars(select(FamilyMember.id))).all())
        before_docs = set((await session.scalars(select(Document.id))).all())
        await session.commit()
        actual = record_explanations.import_explanations

        async def failed_remap(session, rows, family_id, maps, cipher):
            # Exercise a real remap failure AFTER canonical imports; bytes are still DB
            # ciphertext in this transaction, never an external blob-store write.
            docs = (
                await session.scalars(select(Document).where(Document.id.not_in(before_docs)))
            ).all()
            assert docs
            for doc in docs:
                await session.refresh(doc, ["content_ciphertext"])
                assert doc.content_ciphertext
            maps["document"] = {}
            return await actual(session, rows, family_id, maps, cipher)

        monkeypatch.setattr(record_explanations, "import_explanations", failed_remap)
        with pytest.raises(ValueError, match="source is missing"):
            await import_portable_archive(
                session,
                UUID(ctx[1]),
                blob,
                principal,
                dispatcher=InlineDispatcher(),
                actor_user_id=await family_owner(UUID(ctx[1])),
            )
        await session.rollback()  # Existing importer contract: caller owns atomicity.
        assert set((await session.scalars(select(FamilyMember.id))).all()) == before_members
        assert set((await session.scalars(select(Document.id))).all()) == before_docs
        assert len((await session.scalars(select(RecordExplanation))).all()) == 1


def test_real_viewer_fixture_uses_the_exact_archive_envelope_contract():
    from pathlib import Path

    from app.export.record_explanations import parse_envelopes

    rows = parse_envelopes(json.loads(Path("viewer/fixtures/record_explanations.json").read_text()))
    assert len(rows[0].result.sources) == 4
    assert rows[0].disposition == "generation_verification_unavailable"


async def test_export_rechecks_source_metadata_despite_retained_identity_map(client):
    from datetime import date

    from sqlalchemy import update

    from app.models.record import MedicalRecord

    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:
        await _persist(session, ctx, uid, ref)
        retained = await session.get(MedicalRecord, ref.id)
        async with db.SessionLocal() as writer:
            await writer.execute(
                update(MedicalRecord)
                .where(MedicalRecord.id == ref.id)
                .values(occurred_on=date(2026, 1, 1), date_precision="day")
            )
            await writer.commit()
        assert retained.occurred_on != date(2026, 1, 1)
        assert _dataset(await _archive(session, ctx[1], Principal.user(str(uid)))) == []


@pytest.mark.parametrize(
    ("kind", "dataset", "privacy_key"),
    [
        ("record", "records", "excluded_from_processing"),
        ("document", "documents", "exclude_from_processing"),
        ("lab_panel", "lab_panels", "exclude_from_processing"),
        ("supplement", "supplements", "exclude_from_processing"),
    ],
)
async def test_private_import_dependency_rejected_before_destination_writes(
    client, kind, dataset, privacy_key
):
    from sqlalchemy import event

    from app.models.family import FamilyMember

    ctx, uid, ref = await _setup(client, kind=kind)
    target = await _ctx(client, f"private-target-{uuid4()}@example.com")
    principal = Principal.worker("archive")
    async with db.SessionLocal() as session:
        await _persist(session, ctx, uid, ref)
        blob = await _archive(session, ctx[1], Principal.user(str(uid)))
        output = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(blob)) as source, zipfile.ZipFile(output, "w") as dest:
            for info in source.infolist():
                data = source.read(info.filename)
                if info.filename == f"data/{dataset}.json":
                    rows = json.loads(data)
                    dependency = next(row for row in rows if row["id"] == str(ref.id))
                    assert privacy_key in dependency
                    dependency[privacy_key] = True
                    data = json.dumps(rows).encode()
                dest.writestr(info.filename, data)
        before = set((await session.scalars(select(FamilyMember.id))).all())
        writes = []

        def record_flush(session, context, instances):
            writes.extend([*session.new, *session.dirty, *session.deleted])

        event.listen(session.sync_session, "before_flush", record_flush)
        try:
            with pytest.raises(ValueError, match="source is unavailable"):
                await import_portable_archive(
                    session,
                    UUID(target[1]),
                    output.getvalue(),
                    principal,
                    dispatcher=InlineDispatcher(),
                    actor_user_id=await family_owner(UUID(target[1])),
                )
            assert not writes
            assert not session.new
            assert set((await session.scalars(select(FamilyMember.id))).all()) == before
        finally:
            event.remove(session.sync_session, "before_flush", record_flush)


@pytest.mark.parametrize("case", ["boundary", "schema_only", "schema_over", "aggregate_over"])
def test_shared_non_bmp_portable_character_boundaries(case):
    from pathlib import Path

    from app.export.record_explanations import parse_envelopes

    row = json.loads(Path("tests/fixtures/record_explanations_portable_unicode.json").read_text())
    assert len(row["result"]["statements"][0]["text"]) == 800
    assert sum(len(b["text"]) for s in row["result"]["sources"] for b in s["blocks"]) == 24_000
    if case == "schema_only":
        row["result"]["sources"][0]["blocks"][0]["text"] = "🧠"
    elif case == "schema_over":
        row["result"]["statements"][0]["text"] += "🧠"
    elif case == "aggregate_over":
        row["result"]["sources"][0]["blocks"][0]["text"] += "🧠"
    if case.endswith("_over"):
        with pytest.raises(ValueError):
            parse_envelopes([row])
    else:
        assert len(parse_envelopes([row])) == 1


@pytest.mark.parametrize("boundary", ["live", "historical", "export"])
async def test_invalid_saved_connection_fails_closed_without_breaking_originals(client, boundary):
    from app.security.boundary import open_family_cipher

    ctx, uid, ref = await _setup(client)
    principal = Principal.worker("invalid-saved-fixture")
    async with db.SessionLocal() as session:
        row, _, _ = await _persist(session, ctx, uid, ref)
        if boundary == "historical":
            blob = await _archive(session, ctx[1], Principal.user(str(uid)))
            target = await _ctx(client, f"invalid-history-{uuid4()}@example.com")
            await import_portable_archive(
                session,
                UUID(target[1]),
                blob,
                principal,
                dispatcher=InlineDispatcher(),
                actor_user_id=await family_owner(UUID(target[1])),
            )
            await session.commit()
            row = await session.scalar(
                select(RecordExplanation).where(RecordExplanation.family_id == UUID(target[1]))
            )
            ctx = target
        await session.refresh(row, ["payload_ciphertext"])
        async with open_family_cipher(
            session, row.family_id, principal, reason="synthetic malformed saved connection"
        ) as cipher:
            value = json.loads(
                cipher.decrypt_str(
                    row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                )
            )
            value["statements"] = [
                {
                    "section": "connections",
                    "text": "Invalid one-source connection",
                    "evidence_ids": [value["sources"][0]["blocks"][0]["id"]],
                }
            ]
            row.payload_ciphertext = cipher.encrypt_str(
                json.dumps(value), context=row.aad_context("payload_ciphertext")
            )
        await session.commit()
        row_id = row.id
        if boundary == "export":
            assert _dataset(await _archive(session, ctx[1], Principal.user(str(uid)))) == []
            return
    response = await client.get(
        f"/families/{ctx[1]}/record-explanations/{row_id}", headers=_auth(ctx[0])
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"] is None
    assert response.json()["state"] == "stale"


@pytest.mark.parametrize("state", ["basic", "ready"])
async def test_partial_selected_uncertain_date_stays_omitted_through_archive(client, state):
    from datetime import date

    from app.models.record import MedicalRecord
    from app.services.record_explanations.sources import load_source

    ctx, uid, ref = await _setup(client)
    target = await _ctx(client, f"partial-date-{uuid4()}@example.com")
    principal = Principal.worker("partial-date-test")
    async with db.SessionLocal() as session:
        record = await session.get(MedicalRecord, ref.id)
        record.occurred_on = date(2020, 1, 1)
        record.occurred_on_approximate = True
        await session.commit()
        source = await load_source(session, UUID(ctx[1]), ref, principal, user_id=uid)
        chosen = next(block for block in source.blocks if block.field_path == "/body")
        await _persist(session, ctx, uid, ref, state=state, block_ids=[chosen.id])
        blob = await _archive(session, ctx[1], Principal.user(str(uid)))
        saved = _dataset(blob)[0]["result"]["sources"][0]
        assert saved["occurred_on"] is None and saved["canonical"] == {}
        assert saved["blocks"] == [chosen.model_dump(mode="json")]
        await import_portable_archive(
            session,
            UUID(target[1]),
            blob,
            principal,
            dispatcher=InlineDispatcher(),
            actor_user_id=await family_owner(UUID(target[1])),
        )
        await session.commit()
        imported = await session.scalar(
            select(RecordExplanation).where(RecordExplanation.family_id == UUID(target[1]))
        )
        imported_id = imported.id
    response = await client.get(
        f"/families/{target[1]}/record-explanations/{imported_id}", headers=_auth(target[0])
    )
    assert response.status_code == 200, response.text
    saved = response.json()["result"]["sources"][0]
    assert saved["occurred_on"] is None and saved["canonical"] == {}
    assert saved["coverage"]["scope"] == "selected_passages"
    assert [block["text"] for block in saved["blocks"]] == [chosen.text]


pytestmark = pytest.mark.usefixtures("host_restore_runner")
