"""Tests for structured record details (medications/allergies) and generational
tree levels."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers


def _stale_allergy(member, private=False):
    return {
        "member_id": member,
        "record_type": "allergy",
        "title": "Tree nut allergy",
        "occurred_on": "2020-04-03",
        "exclude_from_processing": private,
        "code_system": "icd10",
        "code": "Z91.011",
        "code_display": "Tree nut allergy",
        "details": {"reaction": "Fictional reaction"},
    }


@pytest.mark.asyncio
async def test_json_import_cannot_insert_incoming_legacy_coding(client):
    # The single record writer closed the JSON coding-fidelity gap through the shared writer, so incoming
    # legacy coding takes the same exact-signature guard as every create.
    token, family, member = await _ctx(client, "catalogue-json-src@example.com")
    created = await client.post(
        f"/families/{family}/records", json=_stale_allergy(member), headers=_auth(token)
    )
    assert created.status_code == 201, created.text
    exported = (
        await client.get(
            f"/families/{family}/export", headers=await proof_headers(client, _auth(token), family)
        )
    ).json()
    exported["records"][0].update(code_system="icd10", code="Z91.011", display="Tree nut allergy")
    target_token, target_family, _ = await _ctx(client, "catalogue-json-dst@example.com")
    imported = await client.post(
        f"/families/{target_family}/import", json=exported, headers=_auth(target_token)
    )
    assert imported.status_code == 200, imported.text
    rows = await client.get(f"/families/{target_family}/records", headers=_auth(target_token))
    [row] = rows.json()
    assert row["title"] == "Tree nut allergy"
    assert (row["code_system"], row["code"]) == ("icd10", "Z91.018")


@pytest.mark.asyncio
async def test_voice_cannot_insert_a_coded_allergy_record(client):
    # Voice applies measurement/regimen/journal/episode/food/workout actions,
    # not MedicalRecords; unsupported clinical kinds must remain write-free.
    token, family, member = await _ctx(client, "catalogue-voice@example.com")
    response = await client.post(
        f"/families/{family}/voice-intent/apply",
        json={**_stale_allergy(member), "kind": "allergy"},
        headers=_auth(token),
    )
    assert response.status_code == 422, response.text
    rows = await client.get(f"/families/{family}/records", headers=_auth(token))
    assert rows.json() == []


@pytest.mark.asyncio
async def test_patch_cannot_replace_coding_with_a_stale_catalogue_payload(client):
    token, family, member = await _ctx(client, "catalogue-patch@example.com")
    created = await client.post(
        f"/families/{family}/records",
        json={**_stale_allergy(member), "code": "Z91.018"},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    url = f"/families/{family}/records/{created.json()['id']}"
    patched = await client.patch(
        url,
        json={"code_system": "icd10", "code": "Z91.011", "code_display": "Tree nut allergy"},
        headers=_auth(token),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["code"] == "Z91.018"
    assert (await client.get(url, headers=_auth(token))).json()["code"] == "Z91.018"


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("display", [None, "Tree nut allergy"])
async def test_stale_catalogue_create_returns_and_stores_corrected_code(client, private, display):
    import json
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.audit import AuditAction, AuditLog
    from app.models.family import FamilyMember
    from app.models.record import MedicalRecord
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    token, family, member = await _ctx(client, "catalogue-create@example.com")
    headers = {**_auth(token), "Idempotency-Key": "catalogue-create"}
    body = {**_stale_allergy(member, private), "code_display": display}
    created = await client.post(f"/families/{family}/records", json=body, headers=headers)
    replayed = await client.post(f"/families/{family}/records", json=body, headers=headers)
    assert created.status_code == replayed.status_code == 201
    assert created.json() == replayed.json()
    for response in (created, replayed):
        assert response.json()["code"] == "Z91.018"
        assert response.json()["code_display"] == "Tree nut allergy"
        assert response.json()["occurred_on"] == "2020-04-03"
        assert response.json()["exclude_from_processing"] is private
    read = await client.get(
        f"/families/{family}/records/{created.json()['id']}", headers=_auth(token)
    )
    assert read.json()["code"] == "Z91.018"
    assert read.json()["details"] == body["details"]
    async with db.SessionLocal() as session:
        [row] = (await session.scalars(select(MedicalRecord))).all()
        owner = await session.get(FamilyMember, uuid.UUID(member))
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.user(str(owner.user_id)), reason="test coding"
        ) as cipher:
            assert json.loads(
                cipher.decrypt_str(
                    row.concept_ciphertext, context=row.aad_context("concept_ciphertext")
                )
            ) == {"code": "Z91.018", "display": "Tree nut allergy"}
        actions = (
            await session.scalars(select(AuditLog.action).where(AuditLog.resource == str(row.id)))
        ).all()
        assert actions.count(AuditAction.record_create) == 1
        assert AuditAction.record_update not in actions


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [False, True])
async def test_legacy_catalogue_row_reads_and_unrelated_patch_preserve_coding(client, private):
    import json
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.audit import AuditAction, AuditLog
    from app.models.family import FamilyMember
    from app.models.record import MedicalRecord
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    token, family, member = await _ctx(client, "catalogue-legacy@example.com")
    created = await client.post(
        f"/families/{family}/records", json=_stale_allergy(member, private), headers=_auth(token)
    )
    assert created.status_code == 201, created.text
    rid = uuid.UUID(created.json()["id"])
    async with db.SessionLocal() as session:
        row = await session.get(MedicalRecord, rid)
        owner = await session.get(FamilyMember, uuid.UUID(member))
        async with open_family_cipher(
            session,
            uuid.UUID(family),
            Principal.user(str(owner.user_id)),
            reason="seed legacy fixture",
        ) as cipher:
            row.concept_ciphertext = cipher.encrypt_str(
                json.dumps({"code": "Z91.011", "display": "Tree nut allergy"}),
                context=row.aad_context("concept_ciphertext"),
            )
        before = row.concept_ciphertext
        version = row.content_version
        await session.commit()

    url = f"/families/{family}/records/{rid}"
    single = await client.get(url, headers=_auth(token))
    listed = await client.get(f"/families/{family}/records", headers=_auth(token))
    assert single.json()["code"] == listed.json()[0]["code"] == "Z91.011"
    async with db.SessionLocal() as session:
        row = await session.get(MedicalRecord, rid)
        assert (row.concept_ciphertext, row.content_version) == (before, version)
    patched = await client.patch(
        url, json={"body": "Fictional edit", "occurred_on": "2021-05-06"}, headers=_auth(token)
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["body"] == "Fictional edit"
    assert patched.json()["occurred_on"] == "2021-05-06"
    assert patched.json()["code"] == "Z91.011"
    assert patched.json()["code_display"] == "Tree nut allergy"
    async with db.SessionLocal() as session:
        row = await session.get(MedicalRecord, rid)
        assert row.concept_ciphertext == before
        updates = (
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.resource == str(rid), AuditLog.action == AuditAction.record_update
                )
            )
        ).all()
        assert len(updates) == 1
        assert all(event.reason != "condition_catalog_tree_nut_v1" for event in updates)
    other, foreign, _ = await _ctx(client, "catalogue-foreign@example.com")
    foreign_url = f"/families/{foreign}/records/{rid}"
    assert (await client.get(foreign_url, headers=_auth(other))).status_code == 404
    assert (
        await client.patch(foreign_url, json={"body": "Denied"}, headers=_auth(other))
    ).status_code == 404


@pytest.mark.asyncio
async def test_shared_record_creator_guards_coding_without_http_model(client):
    import uuid

    from app import db
    from app.models.family import FamilyMember
    from app.models.record import RecordType
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.records import create_record, decrypt_concept

    _, family, member = await _ctx(client, "catalogue-service@example.com")
    async with db.SessionLocal() as session:
        owner = await session.get(FamilyMember, uuid.UUID(member))
        principal = Principal.user(str(owner.user_id))
        row = await create_record(
            session,
            family_id=uuid.UUID(family),
            member_id=uuid.UUID(member),
            record_type=RecordType.allergy,
            title="Tree nut allergy",
            principal=principal,
            code_system="icd10",
            code="Z91.011",
        )
        async with open_family_cipher(
            session, uuid.UUID(family), principal, reason="test shared creator"
        ) as cipher:
            assert decrypt_concept(cipher, row) == ("Z91.018", "Tree nut allergy")


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _add_member(client, token, unit_id, name) -> str:
    r = await client.post(
        f"/families/{unit_id}/members", json={"display_name": name}, headers=_auth(token)
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _record_for_patch(client):
    token, unit_id, member_id = await _ctx(client, "record-patch@example.com")
    response = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": member_id,
            "record_type": "condition",
            "occurred_on": "2026-01-01",
            "occurred_on_approximate": True,
            "ended_on": "2026-02-01",
            "title": "Synthetic condition",
            "body": "Synthetic notes",
            "exclude_from_processing": True,
            "is_hereditary": True,
            "inheritance_pattern": "unknown",
            "details": {"severity": "mild"},
        },
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return token, unit_id, response.json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field",
    ["record_type", "occurred_on_approximate", "title", "exclude_from_processing", "is_hereditary"],
)
async def test_record_patch_rejects_required_null_without_writing(client, field):
    import uuid

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select

    from app import db
    from app.main import app
    from app.models.record import MedicalRecord

    token, unit_id, record = await _record_for_patch(client)
    url = f"/families/{unit_id}/records/{record['id']}"
    query = select(MedicalRecord.__table__).where(MedicalRecord.id == uuid.UUID(record["id"]))
    async with db.SessionLocal() as session:
        before = (await session.execute(query)).mappings().one()
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as requests:
        response = await requests.patch(
            url, json={"body": "Must not be saved", field: None}, headers=_auth(token)
        )
    assert response.status_code == 422, response.text
    assert any(
        error["loc"] == ["body", field]
        and "This field cannot be null. Omit it to leave it unchanged." in error["msg"]
        for error in response.json()["detail"]
    )
    async with db.SessionLocal() as session:
        assert (await session.execute(query)).mappings().one() == before
    assert (await client.get(url, headers=_auth(token))).json() == record


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field", ["occurred_on", "ended_on", "body", "inheritance_pattern", "details"]
)
async def test_record_patch_null_clears_nullable_field(client, field):
    token, unit_id, record = await _record_for_patch(client)
    url = f"/families/{unit_id}/records/{record['id']}"
    response = await client.patch(url, json={field: None}, headers=_auth(token))
    assert response.status_code == 200, response.text
    expected = {**record, field: None}
    if field == "occurred_on":
        # Clearing a day leaves an unknown date, never an approximate nothing.
        expected |= {"date_precision": "unknown", "occurred_on_approximate": False}
    assert response.json() == expected
    assert (await client.get(url, headers=_auth(token))).json() == expected


@pytest.mark.asyncio
async def test_record_patch_omitted_fields_stay_unchanged(client):
    token, unit_id, record = await _record_for_patch(client)
    response = await client.patch(
        f"/families/{unit_id}/records/{record['id']}", json={}, headers=_auth(token)
    )
    assert response.status_code == 200, response.text
    assert response.json() == record


@pytest.mark.asyncio
async def test_prescription_with_dates_and_details(client):
    token, unit_id, self_id = await _ctx(client, "rx@example.com")
    r = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "medication",
            "title": "Metformin",
            "occurred_on": "2026-01-01",
            "ended_on": "2026-06-01",
            "details": {"dose": "500", "dose_unit": "mg", "frequency": "twice daily", "route": ""},
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    recs = (await client.get(f"/families/{unit_id}/records", headers=_auth(token))).json()
    rx = next(x for x in recs if x["title"] == "Metformin")
    assert rx["occurred_on"] == "2026-01-01"
    assert rx["ended_on"] == "2026-06-01"
    assert rx["details"]["dose"] == "500"
    assert rx["details"]["frequency"] == "twice daily"
    assert "route" not in rx["details"]  # empty values are dropped


@pytest.mark.asyncio
async def test_intolerance_type_and_reaction(client):
    token, unit_id, self_id = await _ctx(client, "intol@example.com")
    r = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "intolerance",
            "title": "Lactose",
            "details": {"reaction": "bloating", "severity": "mild"},
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    recs = (await client.get(f"/families/{unit_id}/records", headers=_auth(token))).json()
    it = next(x for x in recs if x["record_type"] == "intolerance")
    assert it["details"]["reaction"] == "bloating"


@pytest.mark.asyncio
async def test_incident_type_and_details(client):
    """The incident record type (falls/injuries) round-trips with its
    what-happened structure — injury text + ER-visit flag (string-valued, like
    all details keys)."""
    token, unit_id, self_id = await _ctx(client, "fall@example.com")
    r = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "incident",
            "title": "Fall in the bathroom",
            "occurred_on": "2026-06-20",
            "details": {"injury": "bruised hip", "er_visit": "true"},
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    recs = (await client.get(f"/families/{unit_id}/records", headers=_auth(token))).json()
    inc = next(x for x in recs if x["record_type"] == "incident")
    assert inc["title"] == "Fall in the bathroom"
    assert inc["details"]["injury"] == "bruised hip"
    assert inc["details"]["er_visit"] == "true"


@pytest.mark.asyncio
async def test_tree_generations(client):
    token, unit_id, me = await _ctx(client, "tree@example.com")
    wife = await _add_member(client, token, unit_id, "Wife")
    child = await _add_member(client, token, unit_id, "Kid")
    mother = await _add_member(client, token, unit_id, "Mother")
    sibling = await _add_member(client, token, unit_id, "Brother")

    async def rel(frm, to, t):
        r = await client.post(
            f"/families/{unit_id}/relationships",
            json={"from_member_id": frm, "to_member_id": to, "relation_type": t},
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    await rel(me, wife, "partner")
    await rel(me, child, "parent")  # me is parent of child
    await rel(mother, me, "parent")  # mother is parent of me
    await rel(me, sibling, "sibling")

    tree = (await client.get(f"/families/{unit_id}/tree", headers=_auth(token))).json()
    gen = {n["display_name"]: n["generation"] for n in tree["nodes"]}
    assert gen[tree["nodes"][0]["display_name"]] is not None  # connected
    me_name = next(n["display_name"] for n in tree["nodes"] if n["id"] == me)
    assert gen[me_name] == 0
    assert gen["Wife"] == 0  # partner — same level as me
    assert gen["Brother"] == 0  # sibling — same level
    assert gen["Kid"] == 1  # child — below
    assert gen["Mother"] == -1  # parent — above


@pytest.mark.asyncio
async def test_relationship_list_and_delete(client):
    """Powers the per-person relationship editor: list then remove."""
    token, unit_id, me = await _ctx(client, "rel@example.com")
    wife = await _add_member(client, token, unit_id, "Wife")
    r = await client.post(
        f"/families/{unit_id}/relationships",
        json={"from_member_id": me, "to_member_id": wife, "relation_type": "partner"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    rels = (await client.get(f"/families/{unit_id}/relationships", headers=_auth(token))).json()
    assert len(rels) == 1 and rels[0]["relation_type"] == "partner"

    d = await client.delete(
        f"/families/{unit_id}/relationships/{rels[0]['id']}", headers=_auth(token)
    )
    assert d.status_code == 204
    after = (await client.get(f"/families/{unit_id}/relationships", headers=_auth(token))).json()
    assert after == []


# --- Typed onset age over the encrypted details -------------------------


def _hereditary(member, **extra):
    return {
        "member_id": member,
        "record_type": "condition",
        "title": "Synthetic condition",
        "occurred_on": "2020-04-03",
        "is_hereditary": True,
        **extra,
    }


@pytest.mark.asyncio
async def test_record_onset_patch_preserves_then_clears(client):
    token, family, member = await _ctx(client, "onset-patch@example.com")
    url = f"/families/{family}/records"
    response = await client.post(
        url,
        headers=_auth(token),
        json=_hereditary(
            member,
            onset_age_years=42,
            onset_age_precision="approximate",
            details={"severity": "mild"},
        ),
    )
    assert response.status_code == 201, response.text
    record = response.json()
    assert (record["onset_age_years"], record["onset_age_precision"]) == (42, "approximate")
    item_url = f"{url}/{record['id']}"
    changed = await client.patch(
        item_url, headers=_auth(token), json={"details": {"severity": "moderate"}}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["onset_age_years"] == 42
    assert changed.json()["onset_age_precision"] == "approximate"
    assert changed.json()["occurred_on"] == "2020-04-03"
    cleared = await client.patch(
        item_url,
        headers=_auth(token),
        json={"onset_age_years": None, "onset_age_precision": "unknown"},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["onset_age_years"] is None
    assert cleared.json()["onset_age_precision"] == "unknown"
    assert cleared.json()["details"] == {"severity": "moderate"}


@pytest.mark.asyncio
async def test_record_onset_old_clients_and_boundaries(client):
    token, family, member = await _ctx(client, "onset-old@example.com")
    url = f"/families/{family}/records"
    old = await client.post(url, headers=_auth(token), json=_hereditary(member))
    assert old.status_code == 201, old.text
    assert (old.json()["onset_age_years"], old.json()["onset_age_precision"]) == (None, "unknown")
    renamed = await client.patch(
        f"{url}/{old.json()['id']}", headers=_auth(token), json={"body": "note"}
    )
    assert renamed.json()["onset_age_precision"] == "unknown"
    for age in (0, 130):
        made = await client.post(
            url,
            headers=_auth(token),
            json=_hereditary(
                member, title=f"Edge {age}", onset_age_years=age, onset_age_precision="years"
            ),
        )
        assert made.status_code == 201, made.text
        assert made.json()["onset_age_years"] == age


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "onset",
    [
        {"onset_age_years": -1, "onset_age_precision": "years"},
        {"onset_age_years": 131, "onset_age_precision": "years"},
        {"onset_age_years": True, "onset_age_precision": "years"},
        {"onset_age_years": 42.5, "onset_age_precision": "years"},
        {"onset_age_years": "42", "onset_age_precision": "years"},
        {"onset_age_years": 42, "onset_age_precision": "decade"},
        {"onset_age_years": 42, "onset_age_precision": "unknown"},
        {"onset_age_years": None, "onset_age_precision": "years"},
        {"onset_age_years": 42, "onset_age_precision": None},
        {"onset_age_years": 42, "details": {"onset_age_years": "41"}},
    ],
)
async def test_record_onset_invalid_shapes_refuse_without_writing(client, onset):
    token, family, member = await _ctx(client, "onset-invalid@example.com")
    url = f"/families/{family}/records"
    created = await client.post(
        url,
        headers=_auth(token),
        json=_hereditary(member, onset_age_years=7, onset_age_precision="years"),
    )
    assert created.status_code == 201, created.text
    before = created.json()
    for response in (
        await client.post(url, headers=_auth(token), json=_hereditary(member, **onset)),
        await client.patch(f"{url}/{before['id']}", headers=_auth(token), json=onset),
    ):
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "invalid_onset_age"
        assert "42" not in response.text and "131" not in response.text
    rows = (await client.get(url, headers=_auth(token))).json()
    assert [r["id"] for r in rows] == [before["id"]]
    assert rows[0] == {**before, "catalog_repair_status": rows[0]["catalog_repair_status"]}


@pytest.mark.asyncio
async def test_record_onset_is_stored_encrypted_not_as_a_column(client):
    import json
    import uuid as _uuid

    from app import db
    from app.models.record import MedicalRecord
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    assert not {"onset_age_years", "onset_age_precision"} & set(
        MedicalRecord.__table__.columns.keys()
    )
    token, family, member = await _ctx(client, "onset-cipher@example.com")
    made = await client.post(
        f"/families/{family}/records",
        headers=_auth(token),
        json=_hereditary(member, onset_age_years=42, onset_age_precision="years"),
    )
    user = (await client.get("/me", headers=_auth(token))).json()["id"]
    async with db.SessionLocal() as session:
        row = await session.get(MedicalRecord, _uuid.UUID(made.json()["id"]))
        async with open_family_cipher(
            session, _uuid.UUID(family), Principal.user(user), reason="test onset storage"
        ) as cipher:
            stored = json.loads(
                cipher.decrypt_str(
                    row.details_ciphertext, context=row.aad_context("details_ciphertext")
                )
            )
            assert stored == {"onset_age_years": "42", "onset_age_precision": "years"}
            with pytest.raises(Exception):  # noqa: B017 — bound to the record's own AAD
                cipher.decrypt_str(row.details_ciphertext, context="record:other")


@pytest.mark.asyncio
async def test_record_onset_wrong_family_404_and_idempotent_replay(client):
    token, family, member = await _ctx(client, "onset-owner@example.com")
    other_token, other, _ = await _ctx(client, "onset-other@example.com")
    body = _hereditary(member, onset_age_years=42, onset_age_precision="approximate")
    headers = {**_auth(token), "Idempotency-Key": "onset-create-key-1"}
    first = await client.post(f"/families/{family}/records", headers=headers, json=body)
    again = await client.post(f"/families/{family}/records", headers=headers, json=body)
    assert first.status_code == 201 and again.status_code == 201
    assert again.json()["id"] == first.json()["id"]
    assert again.json()["onset_age_years"] == 42
    foreign = await client.patch(
        f"/families/{other}/records/{first.json()['id']}",
        headers=_auth(other_token),
        json={"onset_age_years": 1, "onset_age_precision": "years"},
    )
    assert foreign.status_code in (403, 404)
    mine = (
        await client.get(f"/families/{family}/records/{first.json()['id']}", headers=_auth(token))
    ).json()
    assert mine["onset_age_years"] == 42


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["post", "patch"])
async def test_none_code_system_is_never_stored_as_coded(client, method):
    # "none" is the vocabulary's no-coding marker, not a system.
    token, family, member = await _ctx(client, f"none-system-{method}@example.com")
    url = f"/families/{family}/records"
    coding = {"code_system": "none", "code": "X", "code_display": "Synthetic"}
    if method == "post":
        response = await client.post(
            url, headers=_auth(token), json={**_hereditary(member), **coding}
        )
    else:
        made = await client.post(url, headers=_auth(token), json=_hereditary(member))
        response = await client.patch(
            f"{url}/{made.json()['id']}", headers=_auth(token), json=coding
        )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "invalid_record_coding"
    assert all(r["code"] is None for r in (await client.get(url, headers=_auth(token))).json())


# --- Deliberate relative capture through the atomic member create -----


async def _counts(client, token, family):
    members = (await client.get(f"/families/{family}/members", headers=_auth(token))).json()
    edges = (await client.get(f"/families/{family}/relationships", headers=_auth(token))).json()
    return members, edges


@pytest.mark.asyncio
async def test_relative_atomic_parent_and_half_sibling_flags(client):
    token, family, me = await _ctx(client, "relative-flags@example.com")
    father = await client.post(
        f"/families/{family}/members",
        headers=_auth(token),
        json={
            "display_name": "Tom",
            "relationship": {
                "other_member_id": me,
                "relation_type": "parent",
                "new_is_parent": True,
            },
        },
    )
    assert father.status_code == 201, father.text
    sibling = await client.post(
        f"/families/{family}/members",
        headers=_auth(token),
        json={
            "display_name": "Sam",
            "relationship": {
                "other_member_id": me,
                "relation_type": "sibling",
                "half": True,
                "link_shared_parents": False,
            },
        },
    )
    assert sibling.status_code == 201, sibling.text
    adopted = await client.post(
        f"/families/{family}/members",
        headers=_auth(token),
        json={
            "display_name": "Ada",
            "relationship": {
                "other_member_id": me,
                "relation_type": "parent",
                "new_is_parent": True,
                "biological": False,
            },
        },
    )
    assert adopted.status_code == 201, adopted.text
    _, edges = await _counts(client, token, family)
    by_from = {(e["from_member_id"], e["to_member_id"]): e for e in edges}
    tom, sam, ada = father.json()["id"], sibling.json()["id"], adopted.json()["id"]
    assert by_from[(tom, me)]["relation_type"] == "parent"
    half = by_from.get((sam, me)) or by_from[(me, sam)]
    assert half["relation_type"] == "sibling" and half["half"] is True
    # Half sibling: Tom never becomes Sam's parent.
    assert (tom, sam) not in by_from
    assert by_from[(ada, me)]["biological"] is False


@pytest.mark.asyncio
async def test_relative_no_edge_is_deliberate(client):
    token, family, _ = await _ctx(client, "relative-none@example.com")
    _, before = await _counts(client, token, family)
    made = await client.post(
        f"/families/{family}/members", headers=_auth(token), json={"display_name": "Robin"}
    )
    assert made.status_code == 201, made.text
    members, edges = await _counts(client, token, family)
    assert len(edges) == len(before)
    assert any(m["id"] == made.json()["id"] for m in members)


@pytest.mark.asyncio
async def test_relative_foreign_anchor_rolls_back_member(client):
    token, family, _ = await _ctx(client, "relative-foreign@example.com")
    _, _, foreign_self = await _ctx(client, "relative-foreign-other@example.com")
    before, edges_before = await _counts(client, token, family)
    refused = await client.post(
        f"/families/{family}/members",
        headers=_auth(token),
        json={
            "display_name": "Tom",
            "relationship": {"other_member_id": foreign_self, "relation_type": "parent"},
        },
    )
    assert refused.status_code == 404, refused.text
    after, edges_after = await _counts(client, token, family)
    assert len(after) == len(before) and len(edges_after) == len(edges_before)


@pytest.mark.asyncio
async def test_relative_atomic_retry_replays_member_and_edge(client):
    token, family, me = await _ctx(client, "relative-retry@example.com")
    body = {
        "display_name": "Tom",
        "relationship": {"other_member_id": me, "relation_type": "parent", "new_is_parent": True},
    }
    headers = {**_auth(token), "Idempotency-Key": "relative-create-key-1"}
    first = await client.post(f"/families/{family}/members", headers=headers, json=body)
    again = await client.post(f"/families/{family}/members", headers=headers, json=body)
    assert first.status_code == 201 and again.status_code == 201
    assert again.json()["id"] == first.json()["id"]
    members, edges = await _counts(client, token, family)
    assert sum(m["display_name"] == "Tom" for m in members) == 1
    assert sum(e["from_member_id"] == first.json()["id"] for e in edges) == 1


@pytest.mark.asyncio
async def test_onset_refusal_is_no_store_and_only_when_onset_is_the_only_error(client):
    token, family, member = await _ctx(client, "onset-422-shape@example.com")
    url = f"/families/{family}/records"
    only_onset = await client.post(
        url,
        headers=_auth(token),
        json=_hereditary(member, onset_age_years="42", onset_age_precision="years"),
    )
    assert only_onset.status_code == 422
    assert only_onset.json()["detail"]["code"] == "invalid_onset_age"
    assert "no-store" in only_onset.headers["cache-control"]
    # Another validation error alongside: the ordinary 422 list, so that error is not hidden.
    mixed = await client.post(
        url,
        headers=_auth(token),
        json={**_hereditary(member, onset_age_years="42"), "record_type": "not-a-type"},
    )
    assert mixed.status_code == 422
    assert isinstance(mixed.json()["detail"], list)
    locs = {tuple(e["loc"]) for e in mixed.json()["detail"]}
    assert ("body", "record_type") in locs
    assert "42" not in mixed.text
