"""Question selection stays encrypted and under the artifact's existing read fences."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import update

import app.db as db
from app.models.family import Membership, Role
from app.models.record import MedicalRecord
from app.models.record_explanation import RecordExplanation
from app.models.user import User
from app.schemas.record_explanations import ExplanationStatement
from app.security.principal import Principal
from app.services.record_explanations.lifecycle import store_result
from app.tasks import InlineDispatcher
from tests.quota_cases import family_owner
from tests.restore_helpers import replay_restored, restore_in_scope
from tests.test_record_explanation_lifecycle import _persist, _read, _setup
from tests.test_record_explanations_api import model_transport as model_transport
from tests.test_scaling_backup import _auth


async def generated(client):
    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:
        row, _, blocks = await _persist(session, ctx, uid, ref, state="ready")
        result = (await _read(session, ctx, uid, row.id)).result
        result = result.model_copy(
            update={
                "statements": [
                    ExplanationStatement(
                        section="summary", text="Recorded information", evidence_ids=[blocks[0].id]
                    ),
                    ExplanationStatement(
                        section="questions", text="What should I ask?", evidence_ids=[blocks[0].id]
                    ),
                ]
            }
        )
        await store_result(session, row, result, Principal.user(str(uid)))
        await session.commit()
        return ctx, uid, ref, row.id


async def test_saved_questions_update_encrypted_payload_and_survive_new_generation(
    client, model_transport
):
    ctx, uid, ref, id = await generated(client)
    url, headers = f"/families/{ctx[1]}/record-explanations", _auth(ctx[0])
    response = await client.put(
        f"{url}/{id}/saved-questions", headers=headers, json={"indices": [1]}
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["saved_question_indices"] == [1]
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, id)
        await session.refresh(row, ["payload_ciphertext"])
        assert b"What should I ask?" not in row.payload_ciphertext
        assert b"saved_question_indices" not in row.payload_ciphertext
        read = await _read(session, ctx, uid, id)
        assert read.state == "ready"
        assert read.result.provenance.generation_identity == "a" * 64
        assert read.result.saved_question_indices == [1]
        await _persist(session, ctx, uid, ref)
    page = await client.get(f"{url}/saved-questions", headers=headers, params={"member_id": ctx[2]})
    assert page.status_code == 200, page.text
    assert [i["id"] for i in page.json()["items"]] == [str(id)]
    assert (
        await client.get(
            f"{url}/saved-questions", headers=headers, params={"member_id": str(uuid4())}
        )
    ).json()["items"] == []
    removed = await client.put(f"{url}/{id}/saved-questions", headers=headers, json={"indices": []})
    assert removed.status_code == 200 and removed.json()["result"]["saved_question_indices"] == []


@pytest.mark.parametrize("indices", [[0], [2], [-1], [1, 1], [True], ["1"], [1, 2, 3, 4]])
async def test_invalid_question_selection_rejected(client, model_transport, indices):
    ctx, uid, ref, id = await generated(client)
    response = await client.put(
        f"/families/{ctx[1]}/record-explanations/{id}/saved-questions",
        headers=_auth(ctx[0]),
        json={"indices": indices},
    )
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("change", ["viewer", "demo", "privacy", "changed", "provider"])
async def test_save_cannot_bypass_role_privacy_revision_or_provider_fence(
    client, model_transport, change
):
    ctx, uid, ref, id = await generated(client)
    initial = await client.put(
        f"/families/{ctx[1]}/record-explanations/{id}/saved-questions",
        headers=_auth(ctx[0]),
        json={"indices": [1]},
    )
    assert initial.status_code == 200
    async with db.SessionLocal() as session:
        if change == "viewer":
            await session.execute(
                update(Membership).where(Membership.user_id == uid).values(role=Role.viewer)
            )
        elif change == "demo":
            await session.execute(update(User).where(User.id == uid).values(is_demo=True))
        elif change == "privacy":
            await session.execute(
                update(MedicalRecord)
                .where(MedicalRecord.id == ref.id)
                .values(exclude_from_processing=True)
            )
        elif change == "changed":
            from datetime import date

            await session.execute(
                update(MedicalRecord)
                .where(MedicalRecord.id == ref.id)
                .values(occurred_on=date(2025, 1, 1))
            )
        else:
            model_transport["identity"] = "b" * 64
        await session.commit()
    response = await client.put(
        f"/families/{ctx[1]}/record-explanations/{id}/saved-questions",
        headers=_auth(ctx[0]),
        json={"indices": [1]},
    )
    assert response.status_code in {403, 404, 422}, response.text
    if change in {"privacy", "changed", "provider"}:
        page = await client.get(
            f"/families/{ctx[1]}/record-explanations/saved-questions", headers=_auth(ctx[0])
        )
        assert page.status_code == 200 and page.json()["items"] == []


async def test_bounded_empty_pages_advance_without_leaking_other_person_or_family(
    client, model_transport
):
    from datetime import UTC, datetime, timedelta

    from tests.test_scaling_backup import _ctx

    ctx, uid, ref, id = await generated(client)
    url, headers = f"/families/{ctx[1]}/record-explanations", _auth(ctx[0])
    assert (
        await client.put(f"{url}/{id}/saved-questions", headers=headers, json={"indices": [1]})
    ).status_code == 200
    async with db.SessionLocal() as session:
        await session.execute(
            update(RecordExplanation)
            .where(RecordExplanation.id == id)
            .values(created_at=datetime(2020, 1, 1, tzinfo=UTC))
        )
        for i in range(50):
            row, _, _ = await _persist(session, ctx, uid, ref, state="ready")
            row.created_at = datetime(2021, 1, 1, tzinfo=UTC) + timedelta(seconds=i)
        await session.commit()
    page = (
        await client.get(f"{url}/saved-questions", headers=headers, params={"member_id": ctx[2]})
    ).json()
    assert page["items"] == [] and page["next_cursor"]
    tail = (
        await client.get(
            f"{url}/saved-questions",
            headers=headers,
            params={"member_id": ctx[2], "cursor": page["next_cursor"]},
        )
    ).json()
    assert [item["id"] for item in tail["items"]] == [str(id)]
    assert tail["next_cursor"] is None
    other = await _ctx(client, f"other-{uuid4()}@example.com")
    assert (
        await client.get(
            f"/families/{other[1]}/record-explanations/saved-questions", headers=_auth(other[0])
        )
    ).json()["items"] == []
    for params in [
        {"cursor": "not-a-cursor"},
        {"cursor": page["next_cursor"], "member_id": str(uuid4())},
    ]:
        assert (
            await client.get(f"{url}/saved-questions", headers=headers, params=params)
        ).status_code == 422
    denied = await client.put(
        f"/families/{other[1]}/record-explanations/{id}/saved-questions",
        headers=_auth(other[0]),
        json={"indices": [1]},
    )
    assert denied.status_code == 404


async def test_saved_questions_roundtrip_keep_historical_identity_and_remapped_citations(
    client, model_transport, monkeypatch
):
    import json

    from sqlalchemy import select

    from app.export.portable import import_portable_archive
    from app.services.record_explanations import generation
    from tests.device_transport import open_family_cipher
    from tests.test_record_explanation_portability import _archive, _dataset
    from tests.test_scaling_backup import _ctx

    ctx, uid, ref, id = await generated(client)
    headers = _auth(ctx[0])
    url = f"/families/{ctx[1]}/record-explanations"
    response = await client.put(
        f"{url}/{id}/saved-questions", headers=headers, json={"indices": [1]}
    )
    assert response.status_code == 200
    target = await _ctx(client, f"import-{uuid4()}@example.com")

    async def identity(*args):
        return "a" * 64

    monkeypatch.setattr(generation, "resolve_generation_identity", identity)
    principal = Principal.worker("saved-question-test")
    async with db.SessionLocal() as session:
        # A patient export: a worker principal names no user to authorise.
        archive = await _archive(session, ctx[1], Principal.user(str(uid)))
        assert _dataset(archive)[0]["result"]["saved_question_indices"] == [1]
        await import_portable_archive(
            session,
            UUID(target[1]),
            archive,
            principal,
            dispatcher=InlineDispatcher(),
            actor_user_id=await family_owner(UUID(target[1])),
        )
        await session.commit()
        row = await session.scalar(
            select(RecordExplanation).where(RecordExplanation.family_id == UUID(target[1]))
        )
        imported_id = row.id
    url = f"/families/{target[1]}/record-explanations"
    headers = _auth(target[0])
    page = (await client.get(f"{url}/saved-questions", headers=headers)).json()
    assert page["items"][0]["id"] == str(imported_id)
    result = page["items"][0]["result"]
    assert result["historical"] is True
    assert (
        result["statements"][1]["evidence_ids"]
        != response.json()["result"]["statements"][1]["evidence_ids"]
    )
    updated = await client.put(
        f"{url}/{imported_id}/saved-questions", headers=headers, json={"indices": []}
    )
    assert updated.status_code == 200 and updated.json()["state"] == "historical"
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, imported_id)
        await session.refresh(row, ["payload_ciphertext"])
        async with open_family_cipher(
            session, UUID(target[1]), principal, reason="check saved identity"
        ) as cipher:
            stored = json.loads(
                cipher.decrypt_str(
                    row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                )
            )
        assert stored["provenance"]["generation_identity"] == "a" * 64
        assert stored["saved_question_indices"] == []
        assert row.state == "historical"


async def test_raw_encrypted_backup_restores_saved_question_indices(
    client, db_session, model_transport
):
    import json

    from app.backup.archive import create_backup_archive, restore_backup_archive
    from tests.device_transport import open_family_cipher

    ctx, uid, ref, id = await generated(client)
    response = await client.put(
        f"/families/{ctx[1]}/record-explanations/{id}/saved-questions",
        headers=_auth(ctx[0]),
        json={"indices": [1]},
    )
    assert response.status_code == 200
    principal = Principal.worker("saved-question-backup-test")
    async with db.SessionLocal() as session:
        spool, _ = await create_backup_archive(session, UUID(ctx[1]), principal)
        blob = spool.read()
        spool.close()
    assert b"What should I ask?" not in blob
    await restore_in_scope(restore_backup_archive, db_session, blob, ctx[3], principal)
    await db_session.commit()
    assert await replay_restored(db_session) == 1  # The restore/replay fence.
    row = await db_session.get(RecordExplanation, id)
    await db_session.refresh(row, ["payload_ciphertext"])
    async with open_family_cipher(
        db_session, UUID(ctx[1]), principal, reason="verify question restore"
    ) as cipher:
        result = json.loads(
            cipher.decrypt_str(
                row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
            )
        )
    assert result["saved_question_indices"] == [1]
    assert result["provenance"]["generation_identity"] == "a" * 64
    assert result["statements"][1]["text"] == "What should I ask?"


@pytest.mark.parametrize("bad_id", [42, {}])
async def test_saved_question_cursor_rejects_non_string_uuid(client, bad_id):
    import base64
    import json

    ctx, _, _ = await _setup(client)
    cursor = (
        base64.urlsafe_b64encode(
            json.dumps([ctx[1], ctx[2], "2026-01-01T00:00:00+00:00", bad_id]).encode()
        )
        .decode()
        .rstrip("=")
    )
    response = await client.get(
        f"/families/{ctx[1]}/record-explanations/saved-questions",
        headers=_auth(ctx[0]),
        params={"member_id": ctx[2], "cursor": cursor},
    )
    assert response.status_code == 422


pytestmark = pytest.mark.usefixtures("host_restore_runner")
