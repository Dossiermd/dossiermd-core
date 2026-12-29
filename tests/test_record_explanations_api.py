"""Real API, encrypted storage and durable queue integration; synthetic transport only."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

import app.db as db
from app.models.ai_job import AiJob
from app.models.record_explanation import RecordExplanation
from tests.test_record_explanation_lifecycle import _setup
from tests.test_scaling_backup import _auth


def endpoint(ctx):
    return f"/families/{ctx[1]}/record-explanations"


async def test_explicit_basic_saved_reused_read_and_deleted_without_sidecar(client, monkeypatch):
    from app.services.record_explanations import generation

    async def forbidden(*args, **kwargs):
        pytest.fail("explicit basic must never contact the sidecar")

    monkeypatch.setattr(generation, "post_json", forbidden)
    ctx, uid, ref = await _setup(client)
    url, headers = endpoint(ctx), _auth(ctx[0])
    payload = {"source": ref.model_dump(mode="json"), "mode": "basic"}
    response = await client.post(url, headers=headers, json=payload)
    assert response.status_code == 200, response.text
    out = response.json()
    assert out["state"] == "basic" and out["result"]["mode"] == "basic"
    assert "no-store" in response.headers["cache-control"]
    replay = await client.post(url, headers=headers, json=payload)
    assert replay.json()["id"] == out["id"]
    read = await client.get(f"{url}/{out['id']}", headers=headers)
    assert read.json() == out
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(out["id"]))
        await session.refresh(row, ["payload_ciphertext", "request_ciphertext"])
        assert b'"sources"' not in row.payload_ciphertext
        assert row.inference_attempts == 0
        assert list((await session.scalars(select(AiJob))).all()) == []
    cache = await client.get(
        f"{url}/cache-status", headers=headers, params=[("ids", out["id"]), ("ids", str(uuid4()))]
    )
    assert cache.json() == [
        {"id": out["id"], "status": "usable"},
        {"id": cache.json()[1]["id"], "status": "discard"},
    ]
    deleted = await client.delete(f"{url}/{out['id']}", headers=headers)
    assert deleted.status_code == 204
    # A repeat, as after a first delete whose answer was lost, is already done.
    assert (await client.delete(f"{url}/{out['id']}", headers=headers)).status_code == 204
    missing = await client.get(f"{url}/{out['id']}", headers=headers)
    assert missing.status_code == 404 and "no-store" in missing.headers["cache-control"]


@pytest.fixture
def model_transport(monkeypatch):
    from app.config import get_settings
    from app.services.record_explanations import generation
    from app.services.record_explanations.transport import Destination

    state = {
        "identity": "a" * 64,
        "available": True,
        "calls": [],
        "hook": None,
        "error": None,
        "probe_hook": None,
        "capability_hook": None,
    }

    async def resolve(*args):
        return Destination("http://ai:8001", "http://ai:8001", "ai", 8001, ("10.0.0.3",))

    async def post(target, path, payload, headers, **kwargs):
        if path.endswith(("/identity", "/capability")) and state["probe_hook"]:
            await state["probe_hook"]()
        if path.endswith("/identity"):
            return {"configuration_id": state["identity"]}
        if path.endswith("/capability"):
            if state.get("capability_hook"):
                await state["capability_hook"]()
            return {
                "configuration_id": state["identity"],
                "available": state["available"],
                "reason": None if state["available"] else "provider_unavailable",
            }
        state["calls"].append(payload)
        if state["hook"]:
            await state["hook"]()
        if state.get("context_limit") and len(payload["blocks"]) > 1:
            return {"status": "unavailable", "reason": "model_context_limit"}
        if state["error"]:
            raise state["error"]
        return {
            "status": "ready",
            "configuration_id": payload["expected_configuration_id"],
            "draft": {
                "statements": [
                    {
                        "section": "summary",
                        "text": "Synthetic explanation.",
                        "evidence_ids": [payload["blocks"][0]["id"]],
                    }
                ],
                "terms": [],
            },
            "provenance": {
                "model": "synthetic",
                "model_revision": None,
                "prompt_version": "record-explanation-v1",
                "profile_version": "fixture-v1",
                "tokenizer_revision": "fixture-v1",
            },
        }

    monkeypatch.setattr(get_settings(), "ai_service_url", "http://ai:8001")
    monkeypatch.setattr(get_settings(), "ai_record_explanation_allowed_origins", "http://ai:8001")
    monkeypatch.setattr(generation, "resolve_destination", resolve)
    monkeypatch.setattr(generation, "post_json", post)
    return state


async def test_durable_generation_has_id_only_job_and_encrypted_result(client, model_transport):
    from app.services.ai_queue import process_next_ai_job

    ctx, uid, ref = await _setup(client)
    url, headers = endpoint(ctx), _auth(ctx[0])
    response = await client.post(url, headers=headers, json={"source": ref.model_dump(mode="json")})
    assert response.status_code == 202, response.text
    id = response.json()["id"]
    async with db.SessionLocal() as session:
        job = await session.scalar(select(AiJob))
        # The family's key travels sealed to the worker, and leaves the row when the job ends.
        assert set(job.payload) == {"explanation_id", "_worker_ticket", "_ticket_family_id"}
        assert job.payload["explanation_id"] == id
        assert job.kind == "explain_record"
    assert await process_next_ai_job(db.SessionLocal)
    out = (await client.get(f"{url}/{id}", headers=headers)).json()
    assert out["state"] == "ready", out
    assert len(model_transport["calls"]) == 1
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(id))
        await session.refresh(row, ["payload_ciphertext"])
        assert row.inference_attempts == 1
        assert b"Synthetic explanation" not in row.payload_ciphertext
        job = await session.scalar(select(AiJob))
        assert job.status == "done" and job.payload == {"explanation_id": id}
    assert "generation_identity" not in out["result"]["provenance"]


@pytest.mark.parametrize("kind", ["record", "document", "lab_panel", "supplement"])
async def test_canonical_service_delete_purges_derivatives(client, kind):
    ctx, uid, ref = await _setup(client, kind=kind)
    url = endpoint(ctx)
    out = await client.post(
        url, headers=_auth(ctx[0]), json={"source": ref.model_dump(mode="json"), "mode": "basic"}
    )
    assert out.status_code == 200, out.text
    from app.models.document import Document
    from app.models.lab import LabPanel
    from app.models.record import MedicalRecord
    from app.models.supplement import Supplement
    from app.security.principal import Principal

    async with db.SessionLocal() as session:
        if kind == "record":
            from app.services.records import delete_record

            await delete_record(session, await session.get(MedicalRecord, ref.id))
        elif kind == "document":
            from app.services.documents import delete_document

            await delete_document(session, await session.get(Document, ref.id))
        elif kind == "lab_panel":
            from app.services.lab import delete_panel

            await delete_panel(
                session, await session.get(LabPanel, ref.id), Principal.worker("test")
            )
        else:
            from app.services.supplement import delete_supplement

            await delete_supplement(session, await session.get(Supplement, ref.id))
        await session.commit()
    async with db.SessionLocal() as session:
        assert await session.get(RecordExplanation, UUID(out.json()["id"])) is None


@pytest.mark.parametrize(
    "kind,path", [("record", "records"), ("lab_panel", "lab-panels"), ("supplement", "supplements")]
)
async def test_privacy_edit_purges_artifact_synchronously(client, kind, path):
    ctx, uid, ref = await _setup(client, kind=kind)
    out = await client.post(
        endpoint(ctx),
        headers=_auth(ctx[0]),
        json={"source": ref.model_dump(mode="json"), "mode": "basic"},
    )
    assert out.status_code == 200, out.text
    edit = await client.patch(
        f"/families/{ctx[1]}/{path}/{ref.id}",
        headers=_auth(ctx[0]),
        json={"exclude_from_processing": True},
    )
    assert edit.status_code == 200, edit.text
    async with db.SessionLocal() as session:
        assert await session.get(RecordExplanation, UUID(out.json()["id"])) is None


async def create_auto(client, ctx, ref, **extra):
    response = await client.post(
        endpoint(ctx), headers=_auth(ctx[0]), json={"source": ref.model_dump(mode="json"), **extra}
    )
    assert response.status_code in {200, 202}, response.text
    return response.json()


async def read_out(client, ctx, id):
    return (await client.get(f"{endpoint(ctx)}/{id}", headers=_auth(ctx[0]))).json()


async def test_ready_identity_outage_unknown_recovery_and_changed_config(client, model_transport):
    from app.services.ai_queue import process_next_ai_job

    ctx, uid, ref = await _setup(client)
    out = await create_auto(client, ctx, ref)
    await process_next_ai_job(db.SessionLocal)
    original = await read_out(client, ctx, out["id"])
    assert original["state"] == "ready"
    model_transport["available"] = False
    assert await read_out(client, ctx, out["id"]) == original
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(out["id"]))
        await session.refresh(row, ["payload_ciphertext"])
        preserved = (
            row.payload_ciphertext,
            row.state,
            row.safe_reason,
            row.generation_token,
            row.inference_attempts,
        )
    model_transport["identity"] = None
    # The temporary unavailable response is a retryable 503, not a 200 "failed" artifact:
    # phones delete a saved copy on the latter.
    unknown = await client.get(f"{endpoint(ctx)}/{out['id']}", headers=_auth(ctx[0]))
    assert unknown.status_code == 503 and unknown.json() == {"detail": "provider_unavailable"}
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(out["id"]))
        await session.refresh(row, ["payload_ciphertext"])
        assert (
            row.payload_ciphertext,
            row.state,
            row.safe_reason,
            row.generation_token,
            row.inference_attempts,
        ) == preserved
    model_transport["identity"] = "a" * 64
    assert await read_out(client, ctx, out["id"]) == original
    model_transport["identity"] = "b" * 64
    assert (await read_out(client, ctx, out["id"]))["state"] == "stale"
    assert len(model_transport["calls"]) == 1


async def test_modes_refresh_dedupe_and_family_cap(client, model_transport):
    from tests.test_record_explanation_sources import _create

    ctx, uid, ref = await _setup(client)
    auto = await create_auto(client, ctx, ref)
    assert await create_auto(client, ctx, ref, refresh=True) == auto
    basic = await create_auto(client, ctx, ref, mode="basic")
    assert basic["id"] != auto["id"] and basic["state"] == "basic"
    second = await _create(client, ctx[:3])
    third = await _create(client, ctx[:3])
    from app.schemas.record_explanations import SourceRef

    await create_auto(client, ctx, SourceRef(kind="record", id=second["id"]))
    capped = await client.post(
        endpoint(ctx), headers=_auth(ctx[0]), json={"source": {"kind": "record", "id": third["id"]}}
    )
    assert capped.status_code == 429
    async with db.SessionLocal() as session:
        assert len(list((await session.scalars(select(AiJob))).all())) == 2


async def test_auto_basic_fallback_can_explicitly_upgrade(client, model_transport):
    ctx, uid, ref = await _setup(client)
    model_transport["available"] = False
    basic = await create_auto(client, ctx, ref)
    assert basic["state"] == "basic"
    model_transport["available"] = True
    fresh = await create_auto(client, ctx, ref, refresh=True)
    assert fresh["state"] == "queued" and fresh["id"] != basic["id"]


@pytest.mark.parametrize("change", ["source", "identity", "membership", "user", "flag", "delete"])
async def test_queued_rechecks_before_inference(client, model_transport, change):
    from app.models.family import Membership
    from app.models.feature_flag import FeatureFlag
    from app.models.record import MedicalRecord
    from app.models.user import User
    from app.services.ai_queue import process_next_ai_job

    ctx, uid, ref = await _setup(client)
    out = await create_auto(client, ctx, ref)
    async with db.SessionLocal() as session:
        if change == "source":
            (await session.get(MedicalRecord, ref.id)).occurred_on_approximate = False
        elif change == "identity":
            model_transport["identity"] = "b" * 64
        elif change == "membership":
            await session.delete(
                await session.scalar(select(Membership).where(Membership.user_id == uid))
            )
        elif change == "user":
            (await session.get(User, uid)).is_active = False
        elif change == "flag":
            (
                await session.scalar(
                    select(FeatureFlag).where(FeatureFlag.key == "record_explanations")
                )
            ).default_enabled = False
        else:
            from app.services.records import delete_record

            await delete_record(session, await session.get(MedicalRecord, ref.id))
        await session.commit()
    await process_next_ai_job(db.SessionLocal)
    assert model_transport["calls"] == []
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(out["id"]))
        if change == "delete":
            assert row is None
        else:
            assert row.state == "stale" and row.inference_attempts == 0


async def test_safe_error_two_durable_attempts_terminal_replay_and_explicit_refresh(
    client, model_transport, caplog
):
    from datetime import UTC, datetime, timedelta

    from app.services.ai_queue import process_next_ai_job

    ctx, uid, ref = await _setup(client)
    out = await create_auto(client, ctx, ref)
    model_transport["error"] = RuntimeError("SECRET_RECORD_TEXT")
    for i in range(4):
        await process_next_ai_job(db.SessionLocal, now=datetime.now(UTC) + timedelta(hours=i))
    assert len(model_transport["calls"]) == 2
    assert "SECRET_RECORD_TEXT" not in caplog.text
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(out["id"]))
        assert row.state == "failed" and row.inference_attempts == 2
        job = await session.scalar(select(AiJob))
        assert "SECRET_RECORD_TEXT" not in (job.error or "")
    replay = await create_auto(client, ctx, ref)
    assert replay["id"] == out["id"] and replay["state"] == "failed"
    assert "SECRET_RECORD_TEXT" not in str(replay)
    basic = await create_auto(client, ctx, ref, mode="basic")
    assert basic["state"] == "basic"
    refreshed = await create_auto(client, ctx, ref, refresh=True)
    assert refreshed["id"] != out["id"] and refreshed["state"] == "queued"


async def test_source_change_between_attempts_is_not_substituted(client, model_transport):
    from datetime import UTC, datetime, timedelta

    from app.models.record import MedicalRecord
    from app.services.ai_queue import process_next_ai_job

    ctx, uid, ref = await _setup(client)
    out = await create_auto(client, ctx, ref)
    model_transport["error"] = RuntimeError("synthetic")
    await process_next_ai_job(db.SessionLocal)
    async with db.SessionLocal() as session:
        (await session.get(MedicalRecord, ref.id)).occurred_on_approximate = False
        await session.commit()
    model_transport["error"] = None
    await process_next_ai_job(db.SessionLocal, now=datetime.now(UTC) + timedelta(hours=1))
    assert len(model_transport["calls"]) == 1
    assert (await read_out(client, ctx, out["id"]))["state"] == "stale"


@pytest.mark.parametrize(
    "kind,flag",
    [
        ("record", "record_explanations"),
        ("document", "documents"),
        ("lab_panel", "labs"),
        ("supplement", "supplements"),
    ],
)
async def test_excluded_or_disabled_never_reaches_cipher_or_provider(
    client, model_transport, monkeypatch, kind, flag
):
    from app.models.document import Document
    from app.models.feature_flag import FeatureFlag
    from app.models.lab import LabPanel
    from app.models.record import MedicalRecord
    from app.models.supplement import Supplement
    from app.security.envelope import FamilyCipher

    ctx, uid, ref = await _setup(client, kind=kind)
    models = {
        "record": MedicalRecord,
        "document": Document,
        "lab_panel": LabPanel,
        "supplement": Supplement,
    }
    async with db.SessionLocal() as session:
        (await session.get(models[kind], ref.id)).exclude_from_processing = True
        await session.commit()

    def forbidden(*args, **kwargs):
        pytest.fail("excluded/disabled source reached cipher")

    monkeypatch.setattr(FamilyCipher, "decrypt_str", forbidden)
    response = await client.post(
        endpoint(ctx), headers=_auth(ctx[0]), json={"source": ref.model_dump(mode="json")}
    )
    assert response.status_code == 422 and response.json()["detail"] == "excluded_from_processing"
    async with db.SessionLocal() as session:
        (await session.get(models[kind], ref.id)).exclude_from_processing = False
        row = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == flag))
        if row:
            row.default_enabled = False
        else:
            session.add(FeatureFlag(key=flag, default_enabled=False))
        await session.commit()
    response = await client.post(
        endpoint(ctx), headers=_auth(ctx[0]), json={"source": ref.model_dump(mode="json")}
    )
    assert response.status_code == 404
    assert model_transport["calls"] == []


async def test_primary_selection_required_and_cache_invalidation(client, model_transport):
    from app.models.record import MedicalRecord
    from tests.test_record_explanation_sources import _create

    ctx, uid, ref = await _setup(client)
    related = await _create(client, ctx[:3])
    manifest = (
        await client.get(f"{endpoint(ctx)}/sources/record/{related['id']}", headers=_auth(ctx[0]))
    ).json()
    payload = {
        "source": ref.model_dump(mode="json"),
        "related_sources": [{"kind": "record", "id": related["id"]}],
        "block_ids": [manifest["source"]["blocks"][0]["id"]],
    }
    rejected = await client.post(endpoint(ctx), headers=_auth(ctx[0]), json=payload)
    assert rejected.status_code == 422 and rejected.json()["detail"] == "invalid_selection"
    assert model_transport["calls"] == []
    out = await create_auto(client, ctx, ref, mode="basic")
    async with db.SessionLocal() as session:
        (await session.get(MedicalRecord, ref.id)).occurred_on_approximate = False
        await session.commit()
    check = await client.get(
        f"{endpoint(ctx)}/cache-status", headers=_auth(ctx[0]), params={"ids": out["id"]}
    )
    assert check.json() == [{"id": out["id"], "status": "discard"}]
    too_many = await client.get(
        f"{endpoint(ctx)}/cache-status", headers=_auth(ctx[0]), params=[("ids", str(uuid4()))] * 101
    )
    assert too_many.status_code == 422 and "no-store" in too_many.headers["cache-control"]


async def test_saved_auto_basic_reused_until_refresh_and_ready_reused_during_outage(
    client, model_transport
):
    from app.services.ai_queue import process_next_ai_job

    ctx, uid, ref = await _setup(client)
    model_transport["available"] = False
    basic = await create_auto(client, ctx, ref)
    model_transport["available"] = True
    assert (await create_auto(client, ctx, ref))["id"] == basic["id"]
    queued = await create_auto(client, ctx, ref, refresh=True)
    await process_next_ai_job(db.SessionLocal)
    model_transport["available"] = False
    reused = await create_auto(client, ctx, ref)
    assert reused["id"] == queued["id"] and reused["state"] == "ready"


@pytest.mark.parametrize("case", ["cross_family", "wrong_member", "nonmember", "private_related"])
async def test_invalid_scopes_never_decrypt_rejected_source_or_infer(
    client, model_transport, monkeypatch, case
):
    from app.security.envelope import FamilyCipher
    from tests.test_record_explanation_sources import _create
    from tests.test_scaling_backup import _ctx

    ctx, uid, ref = await _setup(client)
    other_ctx = await _ctx(client, f"other-{uuid4()}@example.com")
    if case in {"cross_family", "nonmember"}:
        rejected = await _create(client, other_ctx[:3])
    elif case == "wrong_member":
        member = await client.post(
            f"/families/{ctx[1]}/members",
            headers=_auth(ctx[0]),
            json={"display_name": "Synthetic Other"},
        )
        assert member.status_code == 201, member.text
        rejected = await _create(client, (ctx[0], ctx[1], member.json()["id"]))
    else:
        rejected = await _create(client, ctx[:3], exclude_from_processing=True)
    real = FamilyCipher.decrypt_str

    def guarded(self, value, *, context):
        assert context != f"record:{rejected['id']}".encode()
        return real(self, value, context=context)

    monkeypatch.setattr(FamilyCipher, "decrypt_str", guarded)
    if case == "nonmember":
        url = endpoint(other_ctx)
        payload = {"source": {"kind": "record", "id": rejected["id"]}}
    else:
        url = endpoint(ctx)
        payload = {
            "source": ref.model_dump(mode="json"),
            "related_sources": [{"kind": "record", "id": rejected["id"]}],
        }
    response = await client.post(url, headers=_auth(ctx[0]), json=payload)
    assert response.status_code in {403, 404, 422}
    assert model_transport["calls"] == []


async def test_viewer_reads_after_requester_removed_but_cannot_create_or_delete(
    client, model_transport
):
    from app.models.family import Membership, Role
    from app.services.ai_queue import process_next_ai_job
    from tests.test_scaling_backup import _ctx

    ctx, uid, ref = await _setup(client)
    out = await create_auto(client, ctx, ref)
    await process_next_ai_job(db.SessionLocal)
    other = await _ctx(client, f"reader-{uuid4()}@example.com")
    other_id = UUID((await client.get("/me", headers=_auth(other[0]))).json()["id"])
    async with db.SessionLocal() as session:
        session.add(Membership(family_id=UUID(ctx[1]), user_id=other_id, role=Role.viewer))
        await session.delete(
            await session.scalar(select(Membership).where(Membership.user_id == uid))
        )
        await session.commit()
    headers, url = _auth(other[0]), endpoint(ctx)
    ready = await client.get(f"{url}/{out['id']}", headers=headers)
    assert ready.json()["state"] == "ready"
    assert (
        await client.post(url, headers=headers, json={"source": ref.model_dump(mode="json")})
    ).status_code == 403
    assert (await client.delete(f"{url}/{out['id']}", headers=headers)).status_code == 403


async def test_a_refused_delete_is_never_answered_as_done(client):
    from sqlalchemy import update

    from app.models.feature_flag import FeatureFlag

    ctx, _uid, ref = await _setup(client)
    url, headers = endpoint(ctx), _auth(ctx[0])
    payload = {"source": ref.model_dump(mode="json"), "mode": "basic"}
    out = (await client.post(url, headers=headers, json=payload)).json()
    async with db.SessionLocal() as session:
        await session.execute(
            update(FeatureFlag)
            .where(FeatureFlag.key == "record_explanations")
            .values(default_enabled=False)
        )
        await session.commit()
    refused = await client.delete(f"{url}/{out['id']}", headers=headers)
    assert refused.status_code == 404
    async with db.SessionLocal() as session:
        assert await session.get(RecordExplanation, UUID(out["id"])) is not None


async def test_saved_questions_of_a_person_being_erased_are_refused_as_the_feature_refuses(client):
    """Phones drop saved copies only on this feature's own ``source_not_found``."""
    import datetime

    from app.models.family import FamilyMember

    ctx, _uid, _ref = await _setup(client)
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, UUID(ctx[2]))
        member.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    page = await client.get(
        f"{endpoint(ctx)}/saved-questions", headers=_auth(ctx[0]), params={"member_id": ctx[2]}
    )
    assert (page.status_code, page.json()["detail"]) == (404, "source_not_found")


async def test_missing_flag_fails_closed_and_capability_hides_identity(client, model_transport):
    from sqlalchemy import delete

    from app.models.feature_flag import FeatureFlag

    ctx, uid, ref = await _setup(client)
    capability = await client.get(f"{endpoint(ctx)}/capability", headers=_auth(ctx[0]))
    assert capability.status_code == 200
    assert capability.json()["available"] is True
    assert "configuration_id" not in capability.text
    async with db.SessionLocal() as session:
        await session.execute(delete(FeatureFlag).where(FeatureFlag.key == "record_explanations"))
        await session.commit()
    assert (
        await client.post(
            endpoint(ctx), headers=_auth(ctx[0]), json={"source": ref.model_dump(mode="json")}
        )
    ).status_code == 404
    assert model_transport["calls"] == []


@pytest.mark.parametrize(
    "version", ["schema_version", "prompt_version", "library_version", "evidence_builder_version"]
)
async def test_local_version_change_withholds_saved_content(
    client, model_transport, monkeypatch, version
):
    from dataclasses import replace

    from app.services.ai_queue import process_next_ai_job
    from app.services.record_explanations import lifecycle

    ctx, uid, ref = await _setup(client)
    out = await create_auto(client, ctx, ref)
    await process_next_ai_job(db.SessionLocal)
    previous = lifecycle.current_versions()
    changed = replace(previous, **{version: 2 if version == "schema_version" else "changed"})
    monkeypatch.setattr(lifecycle, "current_versions", lambda: changed)
    assert (await read_out(client, ctx, out["id"]))["state"] == "stale"
    assert len(model_transport["calls"]) == 1


async def test_collection_delete_purges_document_derivatives(client):
    from app.models.document import Document, DocumentCollection

    ctx, uid, ref = await _setup(client, kind="document")
    out = await create_auto(client, ctx, ref, mode="basic")
    async with db.SessionLocal() as session:
        collection = DocumentCollection(
            family_id=UUID(ctx[1]), member_id=UUID(ctx[2]), name="Synthetic"
        )
        session.add(collection)
        await session.flush()
        (await session.get(Document, ref.id)).collection_id = collection.id
        cid = collection.id
        await session.commit()
    response = await client.delete(f"/families/{ctx[1]}/collections/{cid}", headers=_auth(ctx[0]))
    assert response.status_code == 204
    async with db.SessionLocal() as session:
        assert await session.get(RecordExplanation, UUID(out["id"])) is None


async def test_unreadable_source_manifest_has_safe_historical_discovery_hook(client, monkeypatch):
    from app.models.document import Document, ParseStatus
    from app.security.envelope import FamilyCipher

    ctx, uid, ref = await _setup(client, kind="document")
    async with db.SessionLocal() as session:
        document = await session.get(Document, ref.id)
        document.parse_status = ParseStatus.skipped
        document.text_ciphertext = None
        await session.commit()

    def forbidden(*args, **kwargs):
        pytest.fail("unreadable/private source must not be decrypted")

    monkeypatch.setattr(FamilyCipher, "decrypt_str", forbidden)
    response = await client.get(f"{endpoint(ctx)}/sources/document/{ref.id}", headers=_auth(ctx[0]))
    assert response.status_code == 200, response.text
    assert response.json() == {
        "source": None,
        "reason": "no_readable_text",
        "latest_result_id": None,
        "latest_comparison_result_id": None,
        "latest_historical_result_id": None,
    }
    async with db.SessionLocal() as session:
        (await session.get(Document, ref.id)).exclude_from_processing = True
        await session.commit()
    private = await client.get(f"{endpoint(ctx)}/sources/document/{ref.id}", headers=_auth(ctx[0]))
    assert private.status_code == 422 and "latest_historical_result_id" not in private.text


@pytest.mark.parametrize("case", ["private", "cross_family"])
async def test_source_discovery_rejects_before_artifact_lookup(client, monkeypatch, case):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.document import Document
    from app.security.envelope import FamilyCipher
    from tests.test_scaling_backup import _ctx

    ctx, uid, ref = await _setup(client, kind="document")
    if case == "private":
        async with db.SessionLocal() as session:
            (await session.get(Document, ref.id)).exclude_from_processing = True
            await session.commit()
        reader = ctx
    else:
        reader = await _ctx(client, f"discovery-{uuid4()}@example.com")
    original = AsyncSession.scalars

    async def guarded(self, statement, *args, **kwargs):
        assert "record_explanations" not in str(statement)
        return await original(self, statement, *args, **kwargs)

    def forbidden(*args, **kwargs):
        pytest.fail("rejected discovery must not decrypt")

    monkeypatch.setattr(AsyncSession, "scalars", guarded)
    monkeypatch.setattr(FamilyCipher, "decrypt_str", forbidden)
    response = await client.get(
        f"{endpoint(reader)}/sources/document/{ref.id}", headers=_auth(reader[0])
    )
    assert response.status_code == (422 if case == "private" else 404)
    assert "latest_historical_result_id" not in response.text


async def test_basic_create_read_discovery_and_cache_do_not_resolve_sidecar(client, monkeypatch):
    from app.services.record_explanations import generation

    ctx, uid, ref = await _setup(client)
    probes = []

    async def unavailable(*args, **kwargs):
        probes.append(True)
        return generation.GenerationContext()

    monkeypatch.setattr(generation, "resolve_generation_context", unavailable)
    out = await create_auto(client, ctx, ref, mode="basic")
    await read_out(client, ctx, out["id"])
    manifest = await client.get(f"{endpoint(ctx)}/sources/record/{ref.id}", headers=_auth(ctx[0]))
    assert manifest.json()["latest_result_id"] == out["id"]
    cache = await client.get(
        f"{endpoint(ctx)}/cache-status", headers=_auth(ctx[0]), params={"ids": out["id"]}
    )
    assert cache.json()[0]["status"] == "usable"
    assert probes == []


async def test_worker_rejects_related_only_saved_selection_before_inference(
    client, model_transport
):
    from app.security.boundary import open_family_cipher
    from app.security.locks import acquire_family_crypto_lock
    from app.security.principal import Principal
    from app.services.ai_queue import process_next_ai_job
    from app.services.record_explanations.lifecycle import load_request
    from tests.test_record_explanation_sources import _create

    ctx, uid, ref = await _setup(client)
    related = await _create(client, ctx[:3])
    out = await create_auto(
        client, ctx, ref, related_sources=[{"kind": "record", "id": related["id"]}]
    )
    principal = Principal.worker("synthetic envelope fixture")
    async with db.SessionLocal() as session:
        await acquire_family_crypto_lock(session, UUID(ctx[1]), blocking=True)
        row = await session.get(RecordExplanation, UUID(out["id"]))
        saved = await load_request(session, row, principal)
        ids = [id for id in saved.selected_block_ids if str(related["id"]) in id]
        saved.request.block_ids = ids
        saved.selected_block_ids = ids
        async with open_family_cipher(
            session, UUID(ctx[1]), principal, reason="synthetic envelope fixture"
        ) as cipher:
            row.request_ciphertext = cipher.encrypt_str(
                saved.model_dump_json(), context=row.aad_context("request_ciphertext")
            )
        await session.commit()
    await process_next_ai_job(db.SessionLocal)
    assert model_transport["calls"] == []
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(out["id"]))
        assert row.state == "stale" and row.inference_attempts == 0


async def test_override_change_during_source_free_probe_never_accepts_mixed_configuration(
    client, model_transport
):
    from app.services.instance_settings import set_setting

    ctx, uid, ref = await _setup(client)

    async def change():
        async with db.SessionLocal() as session:
            await set_setting(session, "ai_chat", {"model": "different"})
            await session.commit()

    model_transport["capability_hook"] = change
    response = await client.post(
        endpoint(ctx), headers=_auth(ctx[0]), json={"source": ref.model_dump(mode="json")}
    )
    assert response.status_code == 422 and response.json()["detail"] == "provider_unavailable"
    async with db.SessionLocal() as session:
        assert (await session.scalar(select(AiJob))) is None
    assert model_transport["calls"] == []


def test_public_schema_has_nullable_history_hook_but_no_configuration_identity():
    from app.main import app

    schema = app.openapi()["components"]["schemas"]
    preview = schema["SourcePreviewOut"]["properties"]
    assert {"source", "reason", "latest_result_id", "latest_historical_result_id"} <= set(preview)
    assert {"type": "null"} in preview["source"]["anyOf"]
    for name, model in schema.items():
        if "GenerationProvenance" in name:
            assert "generation_identity" not in model.get("properties", {})


async def test_effective_flags_explicitly_fail_closed_when_explanation_row_missing(client):
    from sqlalchemy import delete

    from app.models.feature_flag import FeatureFlag

    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:
        await session.execute(delete(FeatureFlag).where(FeatureFlag.key == "record_explanations"))
        await session.commit()
    response = await client.get("/feature-flags", headers=_auth(ctx[0]))
    assert response.status_code == 200
    assert response.json().get("record_explanations") is False


@pytest.mark.parametrize("denied_requester", [False, True])
async def test_active_scan_uses_original_requester_domain_policy(
    client, model_transport, monkeypatch, denied_requester
):
    from app.models.family import Membership, Role
    from app.models.feature_flag import FeatureFlag
    from app.schemas.record_explanations import SourceRef
    from app.services.ai_queue import process_next_ai_job
    from tests.test_record_explanation_sources import _create
    from tests.test_scaling_backup import _ctx

    ctx, uid, lab = await _setup(client, kind="lab_panel")
    queued = await create_auto(client, ctx, lab)
    other = await _ctx(client, f"writer-{uuid4()}@example.com")
    other_id = UUID((await client.get("/me", headers=_auth(other[0]))).json()["id"])
    writer_ctx = (other[0], ctx[1], ctx[2])
    async with db.SessionLocal() as session:
        session.add(Membership(family_id=UUID(ctx[1]), user_id=other_id, role=Role.member))
        session.add(
            FeatureFlag(
                key="labs",
                default_enabled=True,
                rules={"deny": {"users": [str(uid if denied_requester else other_id)]}},
            )
        )
        await session.commit()
    record = await _create(client, ctx[:3])
    ref = SourceRef(kind="record", id=record["id"])
    from app.security.envelope import FamilyCipher

    decrypt = FamilyCipher.decrypt_str

    def reject_lab_decryption(self, value, *, context):
        assert not context.startswith((b"labpanel:", b"labresult:"))
        return decrypt(self, value, context=context)

    monkeypatch.setattr(FamilyCipher, "decrypt_str", reject_lab_decryption)
    assert (await create_auto(client, writer_ctx, ref, mode="basic"))["state"] == "basic"
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(queued["id"]))
        assert row.state == ("stale" if denied_requester else "queued")
        assert row.inference_attempts == 0
    await create_auto(client, writer_ctx, ref)
    second = await _create(client, ctx[:3])
    response = await client.post(
        endpoint(writer_ctx),
        headers=_auth(writer_ctx[0]),
        json={"source": {"kind": "record", "id": second["id"]}},
    )
    assert response.status_code == (202 if denied_requester else 429)
    assert model_transport["calls"] == []
    monkeypatch.setattr(FamilyCipher, "decrypt_str", decrypt)
    await process_next_ai_job(db.SessionLocal)
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(queued["id"]))
        assert row.state == ("stale" if denied_requester else "ready")
    assert len(model_transport["calls"]) == (0 if denied_requester else 1)


@pytest.mark.parametrize(
    ("version", "refresh"),
    [
        ("schema_version", True),
        ("prompt_version", True),
        ("library_version", True),
        ("evidence_builder_version", True),
        ("library_version", False),
    ],
)
async def test_active_local_version_change_creates_fresh_generation(
    client, model_transport, monkeypatch, version, refresh
):
    from dataclasses import replace

    from app.services.ai_queue import process_next_ai_job
    from app.services.record_explanations import lifecycle

    ctx, uid, ref = await _setup(client)
    old = await create_auto(client, ctx, ref)
    previous = lifecycle.current_versions()
    changed = replace(previous, **{version: 2 if version == "schema_version" else "changed"})
    monkeypatch.setattr(lifecycle, "current_versions", lambda: changed)
    fresh = await create_auto(client, ctx, ref, refresh=refresh)
    assert fresh["id"] != old["id"] and fresh["state"] == "queued"
    async with db.SessionLocal() as session:
        old_row = await session.get(RecordExplanation, UUID(old["id"]))
        assert old_row.state == "stale" and old_row.safe_reason == "source_changed"
        assert old_row.inference_attempts == 0
        assert getattr(await session.get(RecordExplanation, UUID(fresh["id"])), version) == getattr(
            changed, version
        )
    await process_next_ai_job(db.SessionLocal)
    assert model_transport["calls"] == []
    await process_next_ai_job(db.SessionLocal)
    assert (await read_out(client, ctx, fresh["id"]))["state"] == "ready"
    assert len(model_transport["calls"]) == 1


async def test_context_limit_is_terminal_without_retry_and_reduced_selection_recovers(
    client, model_transport
):
    from datetime import UTC, datetime, timedelta

    from app.services.ai_queue import process_next_ai_job

    ctx, uid, ref = await _setup(client)
    url, headers = endpoint(ctx), _auth(ctx[0])
    model_transport["context_limit"] = True
    out = await create_auto(client, ctx, ref)
    await process_next_ai_job(db.SessionLocal)
    async with db.SessionLocal() as session:
        assert (await session.scalar(select(AiJob))).status == "failed"
    for i in range(3):
        await process_next_ai_job(db.SessionLocal, now=datetime.now(UTC) + timedelta(hours=i))
    failed = (await client.get(f"{url}/{out['id']}", headers=headers)).json()
    assert failed["state"] == "failed" and failed["reason"] == "model_context_limit", failed
    assert len(model_transport["calls"]) == 1
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(out["id"]))
        assert row.inference_attempts == 1
    block = model_transport["calls"][0]["blocks"][0]["id"]
    reduced = await create_auto(client, ctx, ref, block_ids=[block])
    await process_next_ai_job(db.SessionLocal)
    ready = (await client.get(f"{url}/{reduced['id']}", headers=headers)).json()
    assert ready["state"] == "ready"
    assert len(model_transport["calls"]) == 2
