"""Typed taxonomy on new intake answers, bounded application of legacy
answers, and tolerant reads/restores/imports of legacy record code systems."""

from __future__ import annotations

import copy
import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import select

import app.db as db
from app.models.intake import IntakeSubmission
from app.models.record import MedicalRecord, RecordType
from app.security.principal import Principal
from app.services.records import normalise_record_code_system
from tests.capability_client import intake_submit
from tests.intake_admission_cases import auth, pending_count, seed_submissions
from tests.quota_cases import family_owner
from tests.test_intake import _ctx, _mint_link, _token_from_url

pytestmark = pytest.mark.asyncio

SENSITIVE = "SYNTHETIC-SENSITIVE-SYSTEM"
_DOMAINS = {
    "conditions": {"label": "Synthetic title", "display": "Synthetic display", "code": "X1"},
    "allergies": {"substance": "Synthetic title", "display": "Synthetic display", "code": "X1"},
    "family_history": {
        "condition": "Synthetic title",
        "display": "Synthetic display",
        "code": "X1",
    },
}


def test_normaliser_is_exact_membership():
    for value in ("icd10", "snomed", "loinc"):
        assert normalise_record_code_system(value) == value
    for value in (
        "none",
        "",
        "ICD10",
        "icd-10",
        "old-system",
        "x" * 21,
        7,
        None,
        {"a": 1},
        ["icd10"],
    ):
        assert normalise_record_code_system(value) is None


# --- new requests -----------------------------------------------------------------------


@pytest.mark.security_foundation
@pytest.mark.parametrize("domain", list(_DOMAINS))
@pytest.mark.parametrize("bad", [SENSITIVE, 123, "y" * 25, {"nested": SENSITIVE}])
async def test_new_requests_refuse_unlisted_systems_without_echo(client, domain, bad):
    token, family, member = await _ctx(client, f"d3-tax-{uuid.uuid4().hex[:6]}@example.com")
    item = {**_DOMAINS[domain], "code_system": bad}
    body = {"answers": {domain: [item]}}
    local = await client.post(
        f"/families/{family}/members/{member}/intake-submissions", json=body, headers=auth(token)
    )
    assert local.status_code == 422
    assert local.json()["detail"][0]["loc"][-1] == "code_system"
    assert SENSITIVE not in local.text and "input" not in local.json()["detail"][0]
    link = await _mint_link(client, token, family, member, password_protect=False)
    # The canonical handle route (the former token URL answers a fixed 410).
    public = await intake_submit(client, _token_from_url(link["url"]), body)
    assert public.status_code == 400
    assert public.json() == {"detail": "invalid submission"}
    async with db.SessionLocal() as session:
        assert (await session.scalars(select(IntakeSubmission))).all() == []
        assert (await session.scalars(select(MedicalRecord))).all() == []


@pytest.mark.parametrize("system", ["icd10", "none", None])
async def test_listed_or_absent_systems_apply(client, system):
    token, family, member = await _ctx(client, f"d3-tax-ok-{uuid.uuid4().hex[:6]}@example.com")
    item = {"label": "Synthetic title", "code": "I10"}
    if system is not None:
        item["code_system"] = system
    response = await client.post(
        f"/families/{family}/members/{member}/intake-submissions",
        json={"answers": {"conditions": [item]}},
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    rows = (await client.get(f"/families/{family}/records", headers=auth(token))).json()
    assert len(rows) == 1
    if system == "icd10":
        assert (rows[0]["code_system"], rows[0]["code"]) == ("icd10", "I10")
    else:
        assert (rows[0]["code_system"], rows[0]["code"]) == (None, None)


# --- legacy pending answers -------------------------------------------------------------


async def _legacy_case(client, domain: str, code_system: object):
    token, family, member = await _ctx(client, f"d3-legacy-{uuid.uuid4().hex[:6]}@example.com")
    item = {**_DOMAINS[domain], "code_system": code_system}
    (sub_id,) = await seed_submissions(family, member, 1, answers={domain: [item]})
    return token, family, sub_id


async def _ciphertext(sub_id):
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(IntakeSubmission.answers_ciphertext).where(IntakeSubmission.id == sub_id)
        )


@pytest.mark.security_foundation
@pytest.mark.parametrize("domain", list(_DOMAINS))
@pytest.mark.parametrize("code_system", ["old-system", 42, {"x": 1}, "z" * 30])
async def test_legacy_unknown_taxonomy_is_uncoded_without_rewriting_answers(
    client, domain, code_system
):
    token, family, sub_id = await _legacy_case(client, domain, code_system)
    before = await _ciphertext(sub_id)
    applied = await client.post(
        f"/families/{family}/intake-submissions/{sub_id}/apply", headers=auth(token)
    )
    assert applied.status_code == 200, applied.text
    rows = (await client.get(f"/families/{family}/records", headers=auth(token))).json()
    assert len(rows) == 1
    assert rows[0]["title"] == "Synthetic title"
    assert rows[0]["code_system"] is None
    assert rows[0]["code"] is None
    assert rows[0]["code_display"] == "Synthetic display"
    assert await _ciphertext(sub_id) == before
    detail = await client.get(
        f"/families/{family}/intake-submissions/{sub_id}", headers=auth(token)
    )
    assert detail.json()["answers"][domain][0]["code_system"] == code_system


@pytest.mark.parametrize(
    "answers",
    [
        {"conditions": [{"label": f"Synthetic {i}"} for i in range(201)]},
        {"allergies": ["not an object"]},
        {"family_history": [{"condition": "x" * 201}]},
        {"conditions": {"label": "not a list"}},
        {"conditions": [{"label": "Synthetic", "code_system": "icd10", "code": "c" * 41}]},
    ],
)
async def test_unappliable_legacy_payload_refuses_and_stays_pending(client, answers):
    token, family, member = await _ctx(client, f"d3-unproc-{uuid.uuid4().hex[:6]}@example.com")
    (sub_id,) = await seed_submissions(family, member, 1, answers=answers)
    before = await _ciphertext(sub_id)
    applied = await client.post(
        f"/families/{family}/intake-submissions/{sub_id}/apply", headers=auth(token)
    )
    assert applied.status_code == 422
    assert applied.json()["detail"]["code"] == "intake_answers_unprocessable"
    assert "Synthetic" not in applied.text
    assert await pending_count(family) == 1
    assert await _ciphertext(sub_id) == before
    assert (await client.get(f"/families/{family}/records", headers=auth(token))).json() == []
    detail = await client.get(
        f"/families/{family}/intake-submissions/{sub_id}", headers=auth(token)
    )
    assert detail.status_code == 200
    # Still reviewable: a second attempt answers the same 422, never "already processed".
    again = await client.post(
        f"/families/{family}/intake-submissions/{sub_id}/apply", headers=auth(token)
    )
    assert again.status_code == 422


# --- legacy stored records --------------------------------------------------------------


async def _legacy_record(family: str, member: str, system: str | None, *, display: str | None):
    from app.security.boundary import open_family_cipher

    async with db.SessionLocal() as session:
        record = MedicalRecord(
            id=uuid.uuid4(),
            family_id=uuid.UUID(family),
            member_id=uuid.UUID(member),
            record_type=RecordType.condition,
            code_system=system,
            title_ciphertext=b"",
        )
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.worker("seed"), reason="seed"
        ) as cipher:
            record.title_ciphertext = cipher.encrypt_str(
                "Synthetic title", context=record.aad_context("title_ciphertext")
            )
            if display is not None:
                record.concept_ciphertext = cipher.encrypt_str(
                    json.dumps({"code": "X1", "display": display}),
                    context=record.aad_context("concept_ciphertext"),
                )
        session.add(record)
        await session.commit()
        return record.id


async def test_pre_repair_invalid_system_reads_as_uncoded(client):
    token, family, member = await _ctx(client, "d3-read@example.com")
    await _legacy_record(family, member, "old-system", display="Synthetic display")
    await _legacy_record(family, member, "icd10", display="Coded display")
    rows = (await client.get(f"/families/{family}/records", headers=auth(token))).json()
    by_display = {row["code_display"]: row for row in rows}
    assert by_display["Synthetic display"]["code_system"] is None
    assert by_display["Synthetic display"]["code"] is None
    assert (by_display["Coded display"]["code_system"], by_display["Coded display"]["code"]) == (
        "icd10",
        "X1",
    )


async def test_v2_backup_normalises_record_taxonomy_preserving_ciphertexts(client):
    from app.backup.archive import create_backup_archive
    from app.backup.validation import normalize_backup

    _token, family, member = await _ctx(client, "d3-backup@example.com")
    bad = await _legacy_record(family, member, "old-system", display="Synthetic display")
    good = await _legacy_record(family, member, "snomed", display="Coded display")
    async with db.SessionLocal() as session:
        spool, _ = await create_backup_archive(session, uuid.UUID(family), Principal.worker("b"))
        await session.commit()
        stored = {r.id: r for r in (await session.scalars(select(MedicalRecord))).all()}
    with zipfile.ZipFile(io.BytesIO(spool.read())) as z:
        names = frozenset(z.namelist())
        manifest = json.loads(z.read("manifest.json"))
    validated = normalize_backup(copy.deepcopy(manifest), member_names=names - {"manifest.json"})
    rows = {
        row["id"]: row
        for table in validated.tables
        if table.model is MedicalRecord
        for row in table.rows
    }
    assert rows[bad]["code_system"] is None
    assert rows[good]["code_system"] == "snomed"
    for rid in (bad, good):
        assert rows[rid]["title_ciphertext"] == stored[rid].title_ciphertext
        assert rows[rid]["concept_ciphertext"] == stored[rid].concept_ciphertext


def _portable_entries(schema_version: int, records: list[dict]) -> bytes:
    person = "11111111-2222-4333-8444-555555555555"
    entries = {
        "manifest.json": {
            "format": "dossiermd.archive.v2",
            "schema_version": schema_version,
            "application": "dossiermd",
            "created_at": "2026-10-16T12:00:00+00:00",
            "family": {"id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", "name": "Fictional unit"},
            "counts": {"members": 1, "records": len(records)},
        },
        "data/members.json": [
            {"id": person, "display_name": "Fictional archive person", "is_self": False}
        ],
        "data/records.json": [
            {
                "id": str(uuid.uuid4()),
                "member_id": person,
                "record_type": "condition",
                "title": "Synthetic title",
                "body": None,
                "occurred_on": "2026-10-16",
                **row,
            }
            for row in records
        ],
    }
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as archive:
        for name, value in entries.items():
            archive.writestr(name, json.dumps(value))
    return blob.getvalue()


async def test_uncoded_display_record_renames_without_a_coding_choice(client):
    """Intake taxonomy meets the single record writer: a legacy answer applied as uncoded keeps
    its display, and that display alone does not make the record "coded" — a rename needs no
    replace/clear choice (the clients' codingAfterTitleEdit keys on `code` too)."""
    token, family, sub_id = await _legacy_case(client, "conditions", "old-system")
    applied = await client.post(
        f"/families/{family}/intake-submissions/{sub_id}/apply", headers=auth(token)
    )
    assert applied.status_code == 200, applied.text
    (row,) = (await client.get(f"/families/{family}/records", headers=auth(token))).json()
    assert (row["code"], row["code_display"]) == (None, "Synthetic display")
    renamed = await client.patch(
        f"/families/{family}/records/{row['id']}",
        headers=auth(token),
        json={"title": "Renamed synthetic title"},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["title"] == "Renamed synthetic title"


@pytest.mark.parametrize("schema_version", [3, 4, 6])
async def test_portable_import_normalises_record_taxonomy_preserving_display(
    client, schema_version
):
    from app.export.portable import import_portable_archive
    from app.tasks import InlineDispatcher

    token, family, _ = await _ctx(client, f"d3-portable-{schema_version}@example.com")
    blob = _portable_entries(
        schema_version,
        [
            {"code_system": "old-system", "code": "X1", "display": "Synthetic display"},
            {"code_system": "icd10", "code": "I10", "display": "Coded display"},
        ],
    )
    async with db.SessionLocal() as session:
        await import_portable_archive(
            session,
            uuid.UUID(family),
            blob,
            Principal.worker("test"),
            dispatcher=InlineDispatcher(),
            actor_user_id=await family_owner(family),
        )
        await session.commit()
    rows = (await client.get(f"/families/{family}/records", headers=auth(token))).json()
    by_display = {row["code_display"]: row for row in rows}
    assert (
        by_display["Synthetic display"]["code_system"],
        by_display["Synthetic display"]["code"],
    ) == (None, None)
    assert (by_display["Coded display"]["code_system"], by_display["Coded display"]["code"]) == (
        "icd10",
        "I10",
    )
