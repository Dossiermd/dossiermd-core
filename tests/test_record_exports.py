"""Record fidelity through backup, readable export, portable archive and FHIR.

The legacy controls are the FROZEN older bytes in ``tests/fixtures/record_precision_legacy``
(captured with the unchanged writers; see its README). They are only read here, never
regenerated. New-writer round trips are separate controls."""

from __future__ import annotations

import hashlib
import json
import pathlib
import uuid

import pytest
from sqlalchemy import select

from app.backup.archive import (
    create_backup,
    create_backup_archive,
    restore_backup,
    restore_backup_archive,
)
from app.export.fhir import APPROXIMATE_EXTENSION, LOCAL_CODE_SYSTEM, _resource
from app.models.record import MedicalRecord
from app.security.boundary import open_family_cipher
from app.security.kms import LocalKMS
from app.security.principal import Principal
from app.services.records import decrypt_concept, decrypt_details, record_date_state
from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import clock, egress_actor, proof_headers, receipt_store  # noqa: F401
from tests.restore_helpers import restore_in_scope

LEGACY = pathlib.Path(__file__).parent / "fixtures" / "record_precision_legacy"
PRINCIPAL = Principal.worker("record-precision-test")
pytestmark = pytest.mark.usefixtures("host_restore_runner")


def _provenance() -> dict:
    return json.loads((LEGACY / "provenance.json").read_text())


def test_legacy_record_fixture_provenance_and_digests():
    provenance = _provenance()
    assert provenance["package"] == "record-date-precision"
    assert provenance["phase"] == "before-record-date-precision"
    assert provenance["source_revision"]
    assert provenance["record_precision_columns_present"] is False
    assert {"app/models/record.py", "app/services/records.py"} <= set(
        provenance["source_module_sha256"]
    )
    for name in ("backup-v1.json", "backup-v2.zip", "export.json", "portable.zip"):
        assert (
            hashlib.sha256((LEGACY / name).read_bytes()).hexdigest() == provenance["sha256"][name]
        )
    assert provenance["expected_records"]
    assert provenance["recovery_phrase"]
    assert provenance["source_kms_key"] != provenance["destination_kms_key"]
    # The frozen bytes predate precision: nothing in them may carry it.
    for name in ("backup-v1.json", "export.json"):
        assert b"date_precision" not in (LEGACY / name).read_bytes()


def _expected(provenance: dict) -> dict[str, dict]:
    return {row["title"]: row for row in provenance["expected_records"]}


async def _decoded(session, family_id: uuid.UUID) -> dict[str, dict]:
    rows = list(
        await session.scalars(select(MedicalRecord).where(MedicalRecord.family_id == family_id))
    )
    out = {}
    async with open_family_cipher(session, family_id, PRINCIPAL, reason="verify") as cipher:
        for row in rows:
            title = cipher.decrypt_str(
                row.title_ciphertext, context=row.aad_context("title_ciphertext")
            )
            code, display = decrypt_concept(cipher, row)
            state = record_date_state(row)
            out[title] = {
                "id": str(row.id),
                "date_precision": state.precision,
                "occurred_on": state.occurred_on.isoformat() if state.occurred_on else None,
                "occurred_year": state.occurred_year,
                "occurred_on_approximate": state.approximate,
                "ended_on": state.ended_on.isoformat() if state.ended_on else None,
                "code": code,
                "code_display": display,
                "details": decrypt_details(cipher, row),
                "exclude_from_processing": row.exclude_from_processing,
            }
    return out


def _assert_legacy_dates(decoded: dict[str, dict], expected: dict[str, dict]) -> None:
    for title, want in expected.items():
        got = decoded[title]
        assert got["occurred_on"] == want["occurred_on"], title
        assert got["occurred_year"] is None, title  # a January day is never a year
        assert got["date_precision"] == ("day" if want["occurred_on"] else "unknown"), title
        assert got["exclude_from_processing"] == want["exclude_from_processing"], title


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["v1", "v2"])
async def test_frozen_legacy_backup_restores_under_a_different_kms_key(
    db_session, monkeypatch, fmt
):
    provenance = _provenance()
    destination = LocalKMS(b"\x07" * 32)
    monkeypatch.setattr("app.security.boundary.get_kms", lambda: destination)
    if fmt == "v1":
        archive = json.loads((LEGACY / "backup-v1.json").read_text())
        family_id = await restore_in_scope(
            restore_backup, db_session, archive, provenance["recovery_phrase"], PRINCIPAL
        )
    else:
        family_id = await restore_in_scope(
            restore_backup_archive,
            db_session,
            (LEGACY / "backup-v2.zip").read_bytes(),
            provenance["recovery_phrase"],
            PRINCIPAL,
        )
    await db_session.commit()
    assert str(family_id) == provenance["family_id"]
    decoded = await _decoded(db_session, family_id)
    expected = _expected(provenance)
    _assert_legacy_dates(decoded, expected)
    for title, want in expected.items():
        got = decoded[title]
        assert got["id"] == want["id"]  # ids (and so AAD) preserved
        assert (got["code"], got["code_display"]) == (want["code"], want["code_display"])
        if fmt == "v2":  # v1 never carried these columns
            assert got["occurred_on_approximate"] == want["occurred_on_approximate"]
            assert got["ended_on"] == want["ended_on"]
            assert got["details"] == want["details"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    reg = await client.post(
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
    assert reg.status_code == 201, reg.text
    token = reg.json()["access_token"]
    _RECOVERY[email] = reg.json()["recovery_code"]
    family = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{family}/members", headers=_auth(token))).json()
    return token, family, next(m for m in members if m["is_self"])["id"]


_RECOVERY: dict[str, str] = {}


async def _records(client, token, family) -> dict[str, dict]:
    rows = (await client.get(f"/families/{family}/records", headers=_auth(token))).json()
    return {row["title"]: row for row in rows}


@pytest.mark.asyncio
async def test_frozen_legacy_readable_export_imports_day_and_unknown(client):
    provenance = _provenance()
    token, family, _ = await _ctx(client, "legacy-json@example.com")
    payload = json.loads((LEGACY / "export.json").read_text())
    imported = await client.post(f"/families/{family}/import", json=payload, headers=_auth(token))
    assert imported.status_code == 200, imported.text
    rows = await _records(client, token, family)
    for title, want in _expected(provenance).items():
        got = rows[title]
        assert got["member_id"] != want["member_id"]  # remapped
        assert got["occurred_on"] == want["occurred_on"]
        assert got["occurred_year"] is None
        assert got["date_precision"] == ("day" if want["occurred_on"] else "unknown")
        assert got["occurred_on_approximate"] == want["occurred_on_approximate"]
        assert got["exclude_from_processing"] == want["exclude_from_processing"]


@pytest.mark.asyncio
async def test_frozen_legacy_portable_archive_imports_coding_and_dates(client):
    provenance = _provenance()
    token, family, _ = await _ctx(client, "legacy-portable@example.com")
    imported = await client.post(
        f"/families/{family}/archive/import",
        files={"file": ("archive.zip", (LEGACY / "portable.zip").read_bytes(), "application/zip")},
        headers=_auth(token),
    )
    assert imported.status_code == 200, imported.text
    rows = await _records(client, token, family)
    for title, want in _expected(provenance).items():
        got = rows[title]
        assert got["date_precision"] == ("day" if want["occurred_on"] else "unknown")
        assert got["occurred_year"] is None
        for key in ("occurred_on", "occurred_on_approximate", "ended_on", "code", "details"):
            assert got[key] == want[key], (title, key)
        assert got["exclude_from_processing"] == want["exclude_from_processing"]


YEAR_RECORD = {
    "record_type": "procedure",
    "title": "Synthetic operation <&>",
    "date_precision": "year",
    "occurred_year": 2015,
    "occurred_on_approximate": True,
    "code_system": "snomed",
    "code": "80146002",
    "code_display": "Appendectomy",
    "details": {"outcome": "Successful"},
}


async def _seed_new(client, email):
    token, family, member = await _ctx(client, email)
    created = []
    for spec in (
        YEAR_RECORD,
        {"record_type": "note", "title": "Undated note"},
        {
            "record_type": "condition",
            "title": "Private exact",
            "occurred_on": "2020-04-03",
            "ended_on": "2021-05-06",
            "exclude_from_processing": True,
        },
    ):
        response = await client.post(
            f"/families/{family}/records", headers=_auth(token), json={"member_id": member, **spec}
        )
        assert response.status_code == 201, response.text
        created.append(response.json())
    return token, family, member, created


@pytest.mark.asyncio
async def test_new_year_record_round_trips_readable_export(client):
    token, family, member, _ = await _seed_new(client, "year-json-src@example.com")
    export = (
        await client.get(
            f"/families/{family}/export", headers=await proof_headers(client, _auth(token), family)
        )
    ).json()
    row = next(r for r in export["records"] if r["title"] == YEAR_RECORD["title"])
    assert (row["date_precision"], row["occurred_year"], row["occurred_on"]) == ("year", 2015, None)
    assert (row["code"], row["code_display"], row["details"]) == (
        "80146002",
        "Appendectomy",
        {"outcome": "Successful"},
    )
    # The own-data export keeps the private original.
    assert any(r["title"] == "Private exact" for r in export["records"])
    dst_token, dst_family, _ = await _ctx(client, "year-json-dst@example.com")
    imported = await client.post(
        f"/families/{dst_family}/import", json=export, headers=_auth(dst_token)
    )
    assert imported.status_code == 200, imported.text
    rows = await _records(client, dst_token, dst_family)
    year = rows[YEAR_RECORD["title"]]
    assert (year["date_precision"], year["occurred_year"], year["occurred_on"]) == (
        "year",
        2015,
        None,
    )
    assert year["occurred_on_approximate"] is True
    assert (year["code_system"], year["code"]) == ("snomed", "80146002")
    assert year["details"] == {"outcome": "Successful"}
    private = rows["Private exact"]
    assert private["exclude_from_processing"] is True
    assert (private["occurred_on"], private["ended_on"]) == ("2020-04-03", "2021-05-06")
    assert rows["Undated note"]["date_precision"] == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        {"date_precision": "year", "occurred_year": 2015, "occurred_on": "2015-01-01"},
        {"date_precision": "month", "occurred_on": "2015-01-01"},
        {"date_precision": None},
        {"code_system": "icd10", "code": "E11", "code_display": None, "details": {"x": 1}},
    ],
)
async def test_invalid_import_record_fails_atomically(client, bad):
    token, family, _ = await _ctx(client, f"bad-import-{uuid.uuid4().hex[:6]}@example.com")
    members_url, records_url = f"/families/{family}/members", f"/families/{family}/records"
    before_members = (await client.get(members_url, headers=_auth(token))).json()
    source_member = "10000000-0000-4000-8000-000000000001"
    payload = {
        "format": "dossiermd.export.v1",
        "members": [{"id": source_member, "display_name": "Synthetic relative"}],
        "relationships": [],
        "records": [
            {"member_id": source_member, "record_type": "note", "title": "Unknown first"},
            {"member_id": source_member, "record_type": "condition", "title": "Bad"} | bad,
        ],
    }
    response = await client.post(f"/families/{family}/import", json=payload, headers=_auth(token))
    assert response.status_code == 422, response.text
    assert (await client.get(members_url, headers=_auth(token))).json() == before_members
    assert (await client.get(records_url, headers=_auth(token))).json() == []


@pytest.mark.asyncio
async def test_new_year_record_round_trips_portable_and_v2_backup(client, db_session, monkeypatch):
    token, family, member, created = await _seed_new(client, "year-portable-src@example.com")
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    dst_token, dst_family, _ = await _ctx(client, "year-portable-dst@example.com")
    imported = await client.post(
        f"/families/{dst_family}/archive/import",
        files={"file": ("archive.zip", archive.content, "application/zip")},
        headers=_auth(dst_token),
    )
    assert imported.status_code == 200, imported.text
    rows = await _records(client, dst_token, dst_family)
    year = rows[YEAR_RECORD["title"]]
    assert year["id"] != created[0]["id"]
    assert (year["date_precision"], year["occurred_year"], year["occurred_on"]) == (
        "year",
        2015,
        None,
    )
    assert year["occurred_on_approximate"] is True
    assert year["details"] == {"outcome": "Successful"}

    from app import db

    async with db.SessionLocal() as session:
        spool, _ = await create_backup_archive(session, uuid.UUID(family), PRINCIPAL)
        v1 = await create_backup(session, uuid.UUID(family), PRINCIPAL)
        await session.commit()
        before = {
            row.id: (row.title_ciphertext, row.concept_ciphertext, row.details_ciphertext)
            for row in await session.scalars(
                select(MedicalRecord).where(MedicalRecord.family_id == uuid.UUID(family))
            )
        }
    assert next(r for r in v1["records"] if r["date_precision"] == "year")["occurred_year"] == 2015
    blob = spool.read()
    assert b"Synthetic operation" not in blob  # ciphertext only
    # Restore onto a fresh instance under a DIFFERENT master key, via the recovery phrase.
    monkeypatch.setattr("app.security.boundary.get_kms", lambda: LocalKMS(b"\x07" * 32))
    restored = await restore_in_scope(
        restore_backup_archive,
        db_session,
        blob,
        _RECOVERY["year-portable-src@example.com"],
        PRINCIPAL,
    )
    await db_session.commit()
    after = {
        row.id: (row.title_ciphertext, row.concept_ciphertext, row.details_ciphertext)
        for row in await db_session.scalars(
            select(MedicalRecord).where(MedicalRecord.family_id == restored)
        )
    }
    assert after == before  # date-only restore normalisation never touches ciphertext
    decoded = await _decoded(db_session, restored)
    year = decoded[YEAR_RECORD["title"]]
    assert (year["date_precision"], year["occurred_year"], year["occurred_on"]) == (
        "year",
        2015,
        None,
    )
    assert (year["code"], year["details"]) == ("80146002", {"outcome": "Successful"})


@pytest.mark.parametrize(
    ("record_type", "field"),
    [
        ("condition", "onsetDateTime"),
        ("allergy", "onsetDateTime"),
        ("intolerance", "onsetDateTime"),
        ("procedure", "performedDateTime"),
        ("lab_result", "effectiveDateTime"),
        ("medication", "effectiveDateTime"),
        ("immunization", "occurrenceDateTime"),
        ("family_history", "date"),
        ("incident", "created"),
    ],
)
def test_fhir_year_keeps_precision(record_type, field):
    resource = _resource(
        {
            "id": "record-1",
            "member_id": "member-1",
            "record_type": record_type,
            "title": "Synthetic",
            "date_precision": "year",
            "occurred_year": 2015,
            "occurred_on": None,
        }
    )
    assert resource[field] == "2015"
    assert "2015-01-01" not in str(resource)
    if field != "effectiveDateTime":
        assert "effectiveDateTime" not in resource


def test_fhir_period_dates_carry_approximation_inside_the_period():
    note = _resource(
        {
            "id": "n",
            "member_id": "m",
            "record_type": "note",
            "title": "Note",
            "date_precision": "year",
            "occurred_year": 2015,
            "occurred_on_approximate": True,
        }
    )
    assert note["context"]["period"]["start"] == "2015"
    assert note["context"]["period"]["extension"][0]["url"] == APPROXIMATE_EXTENSION
    assert not {"date", "effectiveDateTime", "_period"} & set(note)
    visit = _resource(
        {
            "id": "v",
            "member_id": "m",
            "record_type": "visit",
            "title": "Visit",
            "occurred_on": "2020-04-03",
            "occurred_on_approximate": True,
        }
    )
    assert visit["period"]["extension"][0]["valueBoolean"] is True
    assert "_period" not in visit


def test_fhir_codings_dates_and_escaping():
    condition = _resource(
        {
            "id": "r",
            "member_id": "m",
            "record_type": "condition",
            "title": "A < B & C",
            "date_precision": "day",
            "occurred_on": "2020-04-03",
            "occurred_on_approximate": True,
            "code_system": "icd10",
            "code": "E11",
            "code_display": "Type 2 diabetes mellitus",
        }
    )
    assert condition["code"]["coding"] == [
        {
            "system": "http://hl7.org/fhir/sid/icd-10-cm",
            "code": "E11",
            "display": "Type 2 diabetes mellitus",
        }
    ]
    assert condition["onsetDateTime"] == "2020-04-03"
    assert condition["_onsetDateTime"]["extension"] == [
        {"url": APPROXIMATE_EXTENSION, "valueBoolean": True}
    ]
    assert "A &lt; B &amp; C" in condition["text"]["div"]
    visit = _resource(
        {
            "id": "v",
            "member_id": "m",
            "record_type": "visit",
            "title": "Visit",
            "occurred_on": "2020-04-03",
            "ended_on": "2020-04-04",
            "code_system": "none",
            "code": "LOCAL1",
            "display": "Portable spelling",
        }
    )
    assert visit["period"] == {"start": "2020-04-03", "end": "2020-04-04"}
    assert visit["type"][0]["coding"][0]["system"] == LOCAL_CODE_SYSTEM
    assert visit["type"][0]["coding"][0]["display"] == "Portable spelling"
    assert "effectiveDateTime" not in visit
    unknown = _resource(
        {
            "id": "u",
            "member_id": "m",
            "record_type": "note",
            "title": "Note",
            "date_precision": "unknown",
        }
    )
    assert not {"effectiveDateTime", "code", "type"} & set(unknown)
    early = _resource(
        {
            "id": "e",
            "member_id": "m",
            "record_type": "condition",
            "title": "Early",
            "date_precision": "year",
            "occurred_year": 1,
        }
    )
    assert early["onsetDateTime"] == "0001"
    history = _resource(
        {
            "id": "h",
            "member_id": "m",
            "record_type": "family_history",
            "title": "FH",
            "code_system": "snomed",
            "code": "1",
        }
    )
    assert history["condition"][0]["code"]["coding"][0]["system"] == "http://snomed.info/sct"


# --- Typed onset age in FHIR (never a fabricated date, never two onset[x]) ---


def _onset_record(record_type="condition", **extra):
    return {
        "id": "record-onset",
        "member_id": "relative-onset",
        "record_type": record_type,
        "title": "Synthetic condition",
        "date_precision": "unknown",
        "occurred_on": None,
        "onset_age_years": 42,
        "onset_age_precision": "approximate",
        **extra,
    }


def test_condition_onset_age_has_no_false_exactness():
    resource = _resource(_onset_record())
    assert resource["onsetAge"]["value"] == 42
    assert resource["onsetAge"]["code"] == "a"
    assert resource["onsetAge"]["system"] == "http://unitsofmeasure.org"
    assert resource["onsetAge"]["extension"] == [
        {
            "url": "https://dossiermd.com/fhir/StructureDefinition/onset-age-approximate",
            "valueBoolean": True,
        }
    ]
    assert "onsetDateTime" not in resource


def test_fhir_exact_and_unknown_onset_age():
    exact = _resource(_onset_record(onset_age_precision="years"))
    assert exact["onsetAge"]["value"] == 42 and "extension" not in exact["onsetAge"]
    unknown = _resource(_onset_record(onset_age_years=None, onset_age_precision="unknown"))
    assert "onsetAge" not in unknown and "extension" not in unknown
    legacy = _resource({k: v for k, v in _onset_record().items() if not k.startswith("onset")})
    assert "onsetAge" not in legacy


def test_fhir_onset_age_beside_a_date_rides_the_extension():
    resource = _resource(_onset_record(date_precision="year", occurred_year=2015))
    assert resource["onsetDateTime"] == "2015"
    assert "onsetAge" not in resource
    [ext] = resource["extension"]
    assert ext["url"] == "https://dossiermd.com/fhir/StructureDefinition/record-onset-age"
    assert ext["valueAge"]["value"] == 42
    assert ext["valueAge"]["extension"][0]["valueBoolean"] is True
    other = _resource(_onset_record("family_history", onset_age_precision="years"))
    assert "onsetAge" not in other
    assert other["extension"][0]["valueAge"]["value"] == 42


# --- Onset through readable export, portable archive and encrypted backup ---

ONSET_PUBLIC = {
    "record_type": "condition",
    "title": "Synthetic onset public",
    "is_hereditary": True,
    "date_precision": "year",
    "occurred_year": 2015,
    "code_system": "icd10",
    "code": "E11",
    "code_display": "Type 2 diabetes mellitus",
    "onset_age_years": 42,
    "onset_age_precision": "approximate",
    "details": {"severity": "mild"},
}
ONSET_PRIVATE = {
    "record_type": "condition",
    "title": "Synthetic onset private",
    "is_hereditary": True,
    "exclude_from_processing": True,
    "onset_age_years": 7,
    "onset_age_precision": "years",
}
ONSET_UNKNOWN = {
    "record_type": "condition",
    "title": "Synthetic onset unknown",
    "is_hereditary": True,
}
ONSET_EXPECTED = {
    ONSET_PUBLIC["title"]: (42, "approximate"),
    ONSET_PRIVATE["title"]: (7, "years"),
    ONSET_UNKNOWN["title"]: (None, "unknown"),
}

LEGACY_ONSET_PAIRS = (
    {"onset_age_years": "forty-two", "onset_age_precision": "years"},
    {"onset_age_years": "42"},
    {"onset_age_years": "131", "onset_age_precision": "years"},
    {"onset_age_years": "42", "onset_age_precision": "unknown"},
)


async def _seed_onset(client, email):
    token, family, member = await _ctx(client, email)
    for spec in (ONSET_PUBLIC, ONSET_PRIVATE, ONSET_UNKNOWN):
        made = await client.post(
            f"/families/{family}/records", headers=_auth(token), json={"member_id": member, **spec}
        )
        assert made.status_code == 201, made.text
    return token, family, member


def _assert_onset_rows(rows: dict[str, dict]) -> None:
    for title, want in ONSET_EXPECTED.items():
        assert (rows[title]["onset_age_years"], rows[title]["onset_age_precision"]) == want, title
    public = rows[ONSET_PUBLIC["title"]]
    assert public["details"] == {
        "severity": "mild",
        "onset_age_years": "42",
        "onset_age_precision": "approximate",
    }
    assert (public["date_precision"], public["occurred_year"]) == ("year", 2015)
    assert public["code"] == "E11"
    private = rows[ONSET_PRIVATE["title"]]
    assert private.get("exclude_from_processing", private.get("excluded_from_processing")) is True


async def _export(client, token, family):
    response = await client.get(
        f"/families/{family}/export", headers=await proof_headers(client, _auth(token), family)
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_onset_json_round_trip_keeps_private_original(client):
    token, family, _ = await _seed_onset(client, "onset-json-src@example.com")
    export = await _export(client, token, family)
    _assert_onset_rows({r["title"]: r for r in export["records"]})
    dst_token, dst_family, _ = await _ctx(client, "onset-json-dst@example.com")
    imported = await client.post(
        f"/families/{dst_family}/import", json=export, headers=_auth(dst_token)
    )
    assert imported.status_code == 200, imported.text
    _assert_onset_rows(await _records(client, dst_token, dst_family))


@pytest.mark.asyncio
async def test_onset_portable_round_trip_keeps_private_original(client):
    token, family, _ = await _seed_onset(client, "onset-portable-src@example.com")
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        _assert_onset_rows({r["title"]: r for r in json.loads(z.read("data/records.json"))})
    dst_token, dst_family, _ = await _ctx(client, "onset-portable-dst@example.com")
    imported = await client.post(
        f"/families/{dst_family}/archive/import",
        files={"file": ("archive.zip", archive.content, "application/zip")},
        headers=_auth(dst_token),
    )
    assert imported.status_code == 200, imported.text
    _assert_onset_rows(await _records(client, dst_token, dst_family))


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [1, 2])
async def test_onset_backup_v1_v2_different_kms_round_trip(
    client, db_session, monkeypatch, version
):
    from app import db
    from app.export.exporter import export_family

    email = f"onset-backup-v{version}@example.com"
    _, family, _ = await _seed_onset(client, email)
    async with db.SessionLocal() as session:
        if version == 1:
            blob = json.dumps(await create_backup(session, uuid.UUID(family), PRINCIPAL)).encode()
        else:
            spool, _ = await create_backup_archive(session, uuid.UUID(family), PRINCIPAL)
            blob = spool.read()
            spool.close()
        await session.commit()
    monkeypatch.setattr("app.security.boundary.get_kms", lambda: LocalKMS(b"\x17" * 32))
    restore = restore_backup_archive
    restored = await restore_in_scope(restore, db_session, blob, _RECOVERY[email], PRINCIPAL)
    await db_session.commit()
    readable = await export_family(db_session, restored, PRINCIPAL)
    await db_session.commit()
    _assert_onset_rows({r["title"]: r for r in readable["records"]})


@pytest.mark.asyncio
async def test_onset_old_archive_defaults_unknown(client):
    payload = json.loads((LEGACY / "export.json").read_text())
    assert all("onset_age_years" not in r for r in payload["records"])
    token, family, _ = await _ctx(client, "onset-legacy-json@example.com")
    imported = await client.post(f"/families/{family}/import", json=payload, headers=_auth(token))
    assert imported.status_code == 200, imported.text
    rows = (await client.get(f"/families/{family}/records", headers=_auth(token))).json()
    assert rows and all(
        (r["onset_age_years"], r["onset_age_precision"]) == (None, "unknown") for r in rows
    )


async def _plant_legacy_onset(client, token, family, member, raw):
    """Historical storage only: bypasses interactive validation in the TEST; everything after
    it runs through production entry points."""
    from app import db

    response = await client.post(
        f"/families/{family}/records",
        headers=_auth(token),
        json={
            "member_id": member,
            "record_type": "condition",
            "title": "Synthetic legacy onset",
            "is_hereditary": True,
            "exclude_from_processing": True,
        },
    )
    assert response.status_code == 201, response.text
    record_id = response.json()["id"]
    async with db.SessionLocal() as session:
        record = await session.get(MedicalRecord, uuid.UUID(record_id))
        async with open_family_cipher(
            session, uuid.UUID(family), PRINCIPAL, reason="seed legacy onset fixture"
        ) as cipher:
            record.details_ciphertext = cipher.encrypt_str(
                json.dumps({"severity": "mild", **raw}),
                context=record.aad_context("details_ciphertext"),
            )
        await session.commit()
    return record_id


def _assert_legacy_onset_row(row, raw):
    assert row["details"] == {"severity": "mild", **raw}
    assert (row["onset_age_years"], row["onset_age_precision"]) == (None, "unknown")
    assert row.get("excluded_from_processing", row.get("exclude_from_processing")) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", LEGACY_ONSET_PAIRS)
@pytest.mark.parametrize("old_projection", [False, True])
async def test_malformed_onset_json_round_trip(client, raw, old_projection):
    suffix = uuid.uuid4().hex[:6]
    token, family, member = await _ctx(client, f"legacy-onset-src-{suffix}@example.com")
    await _plant_legacy_onset(client, token, family, member, raw)
    payload = await _export(client, token, family)
    _assert_legacy_onset_row(payload["records"][0], raw)
    if old_projection:
        payload["records"][0].pop("onset_age_years")
        payload["records"][0].pop("onset_age_precision")
    for step in ("a", "b"):
        target_token, target, _ = await _ctx(client, f"legacy-onset-{step}-{suffix}@example.com")
        imported = await client.post(
            f"/families/{target}/import", headers=_auth(target_token), json=payload
        )
        assert imported.status_code == 200, imported.text
        assert imported.json()["records"] == 1
        payload = await _export(client, target_token, target)
        _assert_legacy_onset_row(payload["records"][0], raw)


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", LEGACY_ONSET_PAIRS)
async def test_malformed_onset_portable_round_trip(client, raw):
    import io
    import zipfile

    suffix = uuid.uuid4().hex[:6]
    token, family, member = await _ctx(client, f"legacy-portable-src-{suffix}@example.com")
    await _plant_legacy_onset(client, token, family, member, raw)
    for step in ("a", "b"):
        archive = await client.get(
            f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
        )
        assert archive.status_code == 200, archive.text
        with zipfile.ZipFile(io.BytesIO(archive.content)) as source:
            _assert_legacy_onset_row(json.loads(source.read("data/records.json"))[0], raw)
        target_token, target, _ = await _ctx(client, f"legacy-portable-{step}-{suffix}@example.com")
        imported = await client.post(
            f"/families/{target}/archive/import",
            headers=_auth(target_token),
            files={"file": ("archive.zip", archive.content, "application/zip")},
        )
        assert imported.status_code == 200, imported.text
        _assert_legacy_onset_row((await _export(client, target_token, target))["records"][0], raw)
        token, family = target_token, target


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", LEGACY_ONSET_PAIRS)
@pytest.mark.parametrize("version", [1, 2])
async def test_malformed_onset_backup_restore(client, db_session, monkeypatch, raw, version):
    from app import db
    from app.export.exporter import export_family

    email = f"legacy-backup-{uuid.uuid4().hex[:6]}@example.com"
    token, family, member = await _ctx(client, email)
    record_id = await _plant_legacy_onset(client, token, family, member, raw)
    async with db.SessionLocal() as session:
        if version == 1:
            blob = json.dumps(await create_backup(session, uuid.UUID(family), PRINCIPAL)).encode()
        else:
            spool, _ = await create_backup_archive(session, uuid.UUID(family), PRINCIPAL)
            blob = spool.read()
            spool.close()
        await session.commit()
    monkeypatch.setattr("app.security.boundary.get_kms", lambda: LocalKMS(b"\x17" * 32))
    restored = await restore_in_scope(
        restore_backup_archive, db_session, blob, _RECOVERY[email], PRINCIPAL
    )
    await db_session.commit()
    row = await db_session.get(MedicalRecord, uuid.UUID(record_id))
    async with open_family_cipher(db_session, restored, PRINCIPAL, reason="verify") as cipher:
        assert json.loads(
            cipher.decrypt_str(
                row.details_ciphertext, context=row.aad_context("details_ciphertext")
            )
        ) == {
            "severity": "mild",
            **raw,
        }
    readable = await export_family(db_session, restored, PRINCIPAL)
    await db_session.commit()
    _assert_legacy_onset_row(readable["records"][0], raw)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["json", "portable"])
async def test_known_onset_conflict_import_is_atomic(client, route):
    import io
    import zipfile

    suffix = uuid.uuid4().hex[:6]
    token, family, _ = await _seed_onset(client, f"onset-conflict-src-{suffix}@example.com")
    dst_token, dst_family, _ = await _ctx(client, f"onset-conflict-dst-{suffix}@example.com")
    members_url = f"/families/{dst_family}/members"
    before = (await client.get(members_url, headers=_auth(dst_token))).json()
    conflict = {"onset_age_years": "42", "onset_age_precision": "years"}
    if route == "json":
        export = await _export(client, token, family)
        export["records"][1]["details"] = conflict
        export["records"][1].update(onset_age_years=43, onset_age_precision="years")
        response = await client.post(
            f"/families/{dst_family}/import", json=export, headers=_auth(dst_token)
        )
    else:
        archive = await client.get(
            f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
        )
        src, out = zipfile.ZipFile(io.BytesIO(archive.content)), io.BytesIO()
        with zipfile.ZipFile(out, "w") as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename == "data/records.json":
                    rows = json.loads(data)
                    rows[1]["details"] = conflict
                    rows[1].update(onset_age_years=43, onset_age_precision="years")
                    data = json.dumps(rows).encode()
                dst.writestr(item, data)
        response = await client.post(
            f"/families/{dst_family}/archive/import",
            files={"file": ("archive.zip", out.getvalue(), "application/zip")},
            headers=_auth(dst_token),
        )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "invalid_onset_age"
    assert (await client.get(members_url, headers=_auth(dst_token))).json() == before
    assert (
        await client.get(f"/families/{dst_family}/records", headers=_auth(dst_token))
    ).json() == []


# --- Over-long coding never breaks a backup/export round trip ---------

LONG_TITLE = "Synthetic " + "very long condition name " * 10  # ~250 characters


async def _portable_round_trip(client, token, family, suffix):
    import io  # noqa: F401

    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    dst_token, dst_family, _ = await _ctx(client, f"long-code-dst-{suffix}@example.com")
    imported = await client.post(
        f"/families/{dst_family}/archive/import",
        files={"file": ("archive.zip", archive.content, "application/zip")},
        headers=_auth(dst_token),
    )
    assert imported.status_code == 200, imported.text
    return await _records(client, dst_token, dst_family)


@pytest.mark.asyncio
async def test_long_title_coded_record_stores_a_bounded_display_and_round_trips(client):
    suffix = uuid.uuid4().hex[:6]
    token, family, member = await _ctx(client, f"long-title-src-{suffix}@example.com")
    assert len(LONG_TITLE) > 200
    made = await client.post(
        f"/families/{family}/records",
        headers=_auth(token),
        json={
            "member_id": member,
            "record_type": "condition",
            "title": LONG_TITLE,
            "code_system": "icd10",
            "code": "E11",
        },
    )
    assert made.status_code == 201, made.text
    assert len(made.json()["code_display"]) <= 200
    rows = await _portable_round_trip(client, token, family, suffix)
    row = rows[LONG_TITLE]
    assert (row["code_system"], row["code"]) == ("icd10", "E11")
    assert len(row["code_display"]) <= 200


@pytest.mark.asyncio
async def test_legacy_over_long_code_and_display_import_as_free_text(client):
    from app import db

    suffix = uuid.uuid4().hex[:6]
    token, family, member = await _ctx(client, f"long-code-src-{suffix}@example.com")
    made = await client.post(
        f"/families/{family}/records",
        headers=_auth(token),
        json={"member_id": member, "record_type": "condition", "title": "Legacy long code"},
    )
    assert made.status_code == 201, made.text
    async with db.SessionLocal() as session:
        record = await session.get(MedicalRecord, uuid.UUID(made.json()["id"]))
        async with open_family_cipher(
            session, uuid.UUID(family), PRINCIPAL, reason="seed legacy long code"
        ) as cipher:
            record.code_system = "icd10"
            record.concept_ciphertext = cipher.encrypt_str(
                json.dumps({"code": "X" * 41, "display": "D" * 250}),
                context=record.aad_context("concept_ciphertext"),
            )
        await session.commit()
    rows = await _portable_round_trip(client, token, family, suffix)
    row = rows["Legacy long code"]
    assert (row["code_system"], row["code"], row["code_display"]) == (None, None, None)


def test_intake_over_long_code_saves_free_text():
    from app.services.intake import _coding

    assert _coding({"code_system": "icd10", "code": "X" * 41}, "Fallback") == (None, None, None)
    system, code, display = _coding(
        {"code_system": "icd10", "code": "E11", "display": "D" * 250}, "Fallback"
    )
    assert (system, code) == ("icd10", "E11") and len(display) <= 200
