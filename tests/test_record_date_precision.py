"""Record date precision (day / year / unknown) and the shared writer's rules.

Pure normaliser vectors first, then real-route create/PATCH/import regressions over the SQLite
harness. Fixed fictional dates only (2015, 2020-04-03, 2021-05-06)."""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app import db
from app.models.audit import AuditAction, AuditLog
from app.models.record import MedicalRecord
from app.services.records import (
    RecordDateState,
    normalise_record_date,
    normalise_restored_record_dates,
)
from tests.account_acceptance import valid_acceptance

INVALID = {"code": "invalid_record_date", "message": "Choose a valid record date and precision."}


def test_legacy_date_clear_merges_before_validation():
    current = RecordDateState("day", date(2020, 4, 3), None, True, None)
    result = normalise_record_date(current, {"occurred_on": None})
    assert result == RecordDateState("unknown", None, None, False, None)


def test_end_inside_start_year_is_possible():
    result = normalise_record_date(
        None,
        {"date_precision": "year", "occurred_year": 2015, "ended_on": date(2015, 2, 1)},
    )
    assert (result.occurred_year, result.occurred_on) == (2015, None)


@pytest.mark.parametrize("year", [1, 2015, 9999])
@pytest.mark.parametrize("approximate", [False, True])
def test_year_normalisation_preserves_precision(year, approximate):
    changes = {
        "date_precision": "year",
        "occurred_year": year,
        "occurred_on": None,
        "occurred_on_approximate": approximate,
    }
    assert normalise_record_date(None, changes) == RecordDateState(
        "year", None, year, approximate, None
    )


@pytest.mark.parametrize("approximate", [False, True])
def test_day_keeps_approximation(approximate):
    changes = {"occurred_on": date(2020, 4, 3), "occurred_on_approximate": approximate}
    assert normalise_record_date(None, changes) == RecordDateState(
        "day", date(2020, 4, 3), None, approximate, None
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"date_precision": None},
        {"date_precision": "month"},
        {"date_precision": "day"},
        {"date_precision": "day", "occurred_on": date(2020, 4, 3), "occurred_year": 2020},
        {"date_precision": "year"},
        {"date_precision": "year", "occurred_year": 0},
        {"date_precision": "year", "occurred_year": 10000},
        {"date_precision": "year", "occurred_year": True},
        {"date_precision": "year", "occurred_year": 2015.5},
        {"date_precision": "year", "occurred_year": 2015, "occurred_on": date(2015, 1, 1)},
        {"date_precision": "unknown", "occurred_year": 2015},
        {"date_precision": "unknown", "occurred_on": date(2020, 4, 3)},
        {"date_precision": "unknown", "occurred_on_approximate": True},
        {"occurred_on": date(2020, 4, 3), "ended_on": date(2020, 4, 2)},
        {"date_precision": "year", "occurred_year": 2015, "ended_on": date(2014, 12, 31)},
    ],
)
def test_invalid_date_shapes_have_value_free_errors(changes):
    with pytest.raises(HTTPException) as error:
        normalise_record_date(None, changes)
    assert error.value.status_code == 422
    assert error.value.detail == INVALID


@pytest.mark.parametrize(
    "changes",
    [{"occurred_on": None}, {"occurred_on_approximate": False}, {"ended_on": None}],
)
def test_legacy_date_touch_cannot_erase_a_year(changes):
    current = RecordDateState("year", None, 2015, True, None)
    with pytest.raises(HTTPException) as error:
        normalise_record_date(current, changes)
    assert error.value.status_code == 409
    assert error.value.detail["code"] == "record_precision_upgrade_required"
    assert normalise_record_date(current, {"body": "Synthetic"}) == current


def test_explicit_transitions_and_legacy_january_are_lossless():
    january = RecordDateState("day", date(2015, 1, 1), None, False, None)
    assert normalise_record_date(january, {}) == january
    year = normalise_record_date(
        january, {"date_precision": "year", "occurred_on": None, "occurred_year": 2015}
    )
    assert year == RecordDateState("year", None, 2015, False, None)
    unknown = normalise_record_date(
        year,
        {
            "date_precision": "unknown",
            "occurred_on": None,
            "occurred_year": None,
            "occurred_on_approximate": False,
        },
    )
    assert unknown == RecordDateState("unknown", None, None, False, None)
    back = normalise_record_date(
        unknown, {"date_precision": "day", "occurred_on": date(2021, 5, 6), "occurred_year": None}
    )
    assert back == RecordDateState("day", date(2021, 5, 6), None, False, None)


def test_restored_legacy_rows_follow_their_actual_day():
    day = normalise_restored_record_dates(
        {"occurred_on": date(2015, 1, 1), "occurred_on_approximate": False, "title": b"x"}
    )
    assert (day["date_precision"], day["occurred_year"], day["title"]) == ("day", None, b"x")
    # An old row could hold a best-guess flag on no date; restore clears it, never invents one.
    unknown = normalise_restored_record_dates(
        {"occurred_on": None, "occurred_on_approximate": True}
    )
    assert (unknown["date_precision"], unknown["occurred_on_approximate"]) == ("unknown", False)
    year = normalise_restored_record_dates(
        {"date_precision": "year", "occurred_year": 2015, "occurred_on_approximate": True}
    )
    assert (year["date_precision"], year["occurred_year"], year["occurred_on"]) == (
        "year",
        2015,
        None,
    )
    with pytest.raises(HTTPException):
        normalise_restored_record_dates({"occurred_year": 2015})


# ---------------------------------------------------------------------------------------------
# Routes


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
    family = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{family}/members", headers=_auth(token))).json()
    return token, family, next(m for m in members if m["is_self"])["id"]


async def _row(record_id: str) -> dict:
    async with db.SessionLocal() as session:
        query = select(MedicalRecord.__table__).where(MedicalRecord.id == uuid.UUID(record_id))
        return dict((await session.execute(query)).mappings().one())


async def _update_audits(family: str) -> int:
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.family_id == uuid.UUID(family),
                AuditLog.action == AuditAction.record_update,
            )
        )


@pytest.mark.asyncio
async def test_year_patch_guard_preserves_ciphertext_and_version(client):
    token, family, member = await _ctx(client, "year-patch@example.com")
    url = f"/families/{family}/records"
    created = await client.post(
        url,
        headers=_auth(token),
        json={
            "member_id": member,
            "record_type": "condition",
            "title": "Synthetic year",
            "date_precision": "year",
            "occurred_year": 2015,
            "occurred_on_approximate": True,
            "body": "Original body",
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["date_precision"], body["occurred_year"], body["occurred_on"]) == (
        "year",
        2015,
        None,
    )
    target = f"{url}/{body['id']}"
    before, audits = await _row(body["id"]), await _update_audits(family)
    refused = await client.patch(
        target, headers=_auth(token), json={"body": "Must not persist", "occurred_on": None}
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "record_precision_upgrade_required"
    assert await _row(body["id"]) == before
    assert await _update_audits(family) == audits

    saved = await client.patch(target, headers=_auth(token), json={"body": "Changed body"})
    assert saved.status_code == 200, saved.text
    out = saved.json()
    assert (out["date_precision"], out["occurred_year"], out["occurred_on"]) == ("year", 2015, None)
    assert out["occurred_on_approximate"] is True
    after = await _row(body["id"])
    assert after["title_ciphertext"] == before["title_ciphertext"]
    assert after["content_version"] == before["content_version"] + 1

    # A no-op save (an editor resending every field) changes nothing and bumps nothing.
    same = await client.patch(
        target,
        headers=_auth(token),
        json={
            "title": "Synthetic year",
            "body": "Changed body",
            "date_precision": "year",
            "occurred_year": 2015,
            "occurred_on": None,
            "occurred_on_approximate": True,
        },
    )
    assert same.status_code == 200, same.text
    assert (await _row(body["id"]))["content_version"] == after["content_version"]

    # Explicit transitions round-trip: year -> unknown -> day.
    unknown = await client.patch(
        target,
        headers=_auth(token),
        json={
            "date_precision": "unknown",
            "occurred_on": None,
            "occurred_year": None,
            "occurred_on_approximate": False,
        },
    )
    assert unknown.status_code == 200, unknown.text
    assert unknown.json()["date_precision"] == "unknown"
    day = await client.patch(
        target,
        headers=_auth(token),
        json={"date_precision": "day", "occurred_on": "2020-04-03", "occurred_year": None},
    )
    assert day.status_code == 200, day.text
    assert (day.json()["date_precision"], day.json()["occurred_on"]) == ("day", "2020-04-03")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"date_precision": None},
        {"date_precision": "month", "occurred_on": "2020-04-03"},
        {"date_precision": "year", "occurred_year": 2015, "occurred_on": "2015-01-01"},
        {"date_precision": "year", "occurred_year": True},
        {"date_precision": "year", "occurred_year": 10000},
        {"occurred_on": "2020-04-03", "ended_on": "2020-04-02"},
    ],
)
async def test_invalid_create_dates_are_refused_without_a_row(client, payload):
    token, family, member = await _ctx(client, f"bad-date-{uuid.uuid4().hex[:8]}@example.com")
    response = await client.post(
        f"/families/{family}/records",
        headers=_auth(token),
        json={"member_id": member, "record_type": "condition", "title": "Synthetic"} | payload,
    )
    assert response.status_code == 422, response.text
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(MedicalRecord)) == 0


@pytest.mark.asyncio
async def test_default_create_is_unknown_never_today(client):
    token, family, member = await _ctx(client, "unknown-default@example.com")
    response = await client.post(
        f"/families/{family}/records",
        headers=_auth(token),
        json={"member_id": member, "record_type": "note", "title": "Synthetic note"},
    )
    assert response.status_code == 201, response.text
    out = response.json()
    assert (out["date_precision"], out["occurred_on"], out["occurred_year"]) == (
        "unknown",
        None,
        None,
    )
    assert out["occurred_on_approximate"] is False


@pytest.mark.asyncio
async def test_check_constraints_refuse_contradictory_rows(client):
    """The three shape CHECKs hold even for a writer that bypasses the service."""
    from sqlalchemy.exc import IntegrityError

    token, family, member = await _ctx(client, "shape-check@example.com")
    created = await client.post(
        f"/families/{family}/records",
        headers=_auth(token),
        json={"member_id": member, "record_type": "note", "title": "Synthetic"},
    )
    record_id = uuid.UUID(created.json()["id"])
    for values in (
        {"date_precision": "day"},
        {"date_precision": "year"},
        {"date_precision": "year", "occurred_year": 2015, "occurred_on": date(2015, 1, 1)},
        {"date_precision": "unknown", "occurred_on_approximate": True},
        {"date_precision": "month"},
    ):
        async with db.SessionLocal() as session:
            with pytest.raises(IntegrityError):
                await session.execute(
                    MedicalRecord.__table__.update()
                    .where(MedicalRecord.id == record_id)
                    .values(values)
                )
                await session.commit()


async def _coded(client, email):
    token, family, member = await _ctx(client, email)
    url = f"/families/{family}/records"
    response = await client.post(
        url,
        headers=_auth(token),
        json={
            "member_id": member,
            "record_type": "condition",
            "title": "Synthetic coded term",
            "code_system": "icd10",
            "code": "E11",
            "code_display": "Type 2 diabetes mellitus",
        },
    )
    assert response.status_code == 201, response.text
    return token, family, f"{url}/{response.json()['id']}", response.json()["id"]


@pytest.mark.asyncio
async def test_patch_coding_requires_choice_then_can_clear(client):
    token, family, target, record_id = await _coded(client, "coded-choice@example.com")
    before, audits = await _row(record_id), await _update_audits(family)
    refused = await client.patch(
        target, headers=_auth(token), json={"title": "Different synthetic term"}
    )
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "record_coding_choice_required"
    assert await _row(record_id) == before
    assert await _update_audits(family) == audits
    saved = await client.patch(
        target,
        headers=_auth(token),
        json={
            "title": "Different synthetic term",
            "code_system": None,
            "code": None,
            "code_display": None,
        },
    )
    assert saved.status_code == 200, saved.text
    out = saved.json()
    assert [out[key] for key in ("code_system", "code", "code_display")] == [None, None, None]
    assert (await _row(record_id))["concept_ciphertext"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"title": "synthetic  CODED term"},  # case/whitespace-only is not a material rename
        {"body": "Synthetic body"},
        {"date_precision": "year", "occurred_year": 2015, "occurred_on": None},
        {"details": {"severity": "mild"}},
    ],
)
async def test_unrelated_edit_keeps_the_saved_code(client, change):
    token, family, target, record_id = await _coded(
        client, f"coded-keep-{uuid.uuid4().hex[:6]}@example.com"
    )
    concept = (await _row(record_id))["concept_ciphertext"]
    saved = await client.patch(target, headers=_auth(token), json=change)
    assert saved.status_code == 200, saved.text
    assert (saved.json()["code"], saved.json()["code_display"]) == (
        "E11",
        "Type 2 diabetes mellitus",
    )
    assert (await _row(record_id))["concept_ciphertext"] == concept  # bytes untouched


@pytest.mark.asyncio
async def test_patch_replaces_the_code_deliberately(client):
    token, family, target, record_id = await _coded(client, "coded-replace@example.com")
    saved = await client.patch(
        target,
        headers=_auth(token),
        json={
            "title": "Synthetic replacement",
            "code_system": "snomed",
            "code": "44054006",
            "code_display": "Diabetes mellitus type 2",
        },
    )
    assert saved.status_code == 200, saved.text
    out = saved.json()
    assert (out["code_system"], out["code"], out["code_display"]) == (
        "snomed",
        "44054006",
        "Diabetes mellitus type 2",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "triad",
    [
        {"code_system": "icd10", "code": None, "code_display": None},
        {"code_system": None, "code": "E11", "code_display": "Synthetic"},
        {"code_system": "icd10", "code": "  ", "code_display": "Synthetic"},
        {"code_system": "icd10", "code": "E11"},
    ],
)
async def test_incomplete_coding_is_refused_without_change(client, triad):
    token, family, target, record_id = await _coded(
        client, f"coded-bad-{uuid.uuid4().hex[:6]}@example.com"
    )
    before = await _row(record_id)
    refused = await client.patch(target, headers=_auth(token), json=triad)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "invalid_record_coding"
    assert await _row(record_id) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "coding",
    [
        {"code_system": "icd10"},
        {"code_display": "Display only"},
        {"code_system": "icd10", "code": " ", "code_display": "Synthetic"},
    ],
)
async def test_incomplete_create_coding_is_refused(client, coding):
    token, family, member = await _ctx(client, f"create-bad-{uuid.uuid4().hex[:6]}@example.com")
    response = await client.post(
        f"/families/{family}/records",
        headers=_auth(token),
        json={"member_id": member, "record_type": "condition", "title": "Synthetic"} | coding,
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "invalid_record_coding"


@pytest.mark.asyncio
async def test_patch_of_a_foreign_or_erasing_record_opens_no_cipher(client, monkeypatch):
    from app.services import records

    token, family, target, record_id = await _coded(client, "coded-owner@example.com")
    other_token, other_family, _ = await _ctx(client, "coded-foreign@example.com")
    opened = []
    original = records.open_family_cipher

    def tracking(*args, **kwargs):
        opened.append(args[1])
        return original(*args, **kwargs)

    monkeypatch.setattr(records, "open_family_cipher", tracking)
    foreign = await client.patch(
        f"/families/{other_family}/records/{record_id}",
        headers=_auth(other_token),
        json={"body": "Synthetic"},
    )
    assert foreign.status_code in (403, 404), foreign.text
    assert opened == []


def test_stored_end_before_start_is_history_not_an_error():
    """A pre-0360 row may hold an end before its start: reads, restores and unrelated edits
    keep it; only a write that touches the date is held to the chronology rule."""
    legacy = RecordDateState("day", date(2021, 5, 6), None, False, date(2020, 4, 3))
    assert normalise_record_date(legacy, {"body": "Synthetic"}) == legacy
    with pytest.raises(HTTPException):
        normalise_record_date(legacy, {"occurred_on_approximate": True})
    restored = normalise_restored_record_dates(
        {"occurred_on": date(2021, 5, 6), "ended_on": date(2020, 4, 3)}
    )
    assert (restored["occurred_on"], restored["ended_on"]) == (date(2021, 5, 6), date(2020, 4, 3))


@pytest.mark.asyncio
async def test_reads_and_unrelated_edits_survive_a_reversed_legacy_end(client):
    token, family, member = await _ctx(client, "reversed-end@example.com")
    created = await client.post(
        f"/families/{family}/records",
        headers=_auth(token),
        json={"member_id": member, "record_type": "condition", "title": "Synthetic"},
    )
    record_id = created.json()["id"]
    async with db.SessionLocal() as session:
        await session.execute(
            MedicalRecord.__table__.update()
            .where(MedicalRecord.id == uuid.UUID(record_id))
            .values(date_precision="day", occurred_on=date(2021, 5, 6), ended_on=date(2020, 4, 3))
        )
        await session.commit()
    url = f"/families/{family}/records/{record_id}"
    read = await client.get(url, headers=_auth(token))
    assert read.status_code == 200, read.text
    assert (read.json()["occurred_on"], read.json()["ended_on"]) == ("2021-05-06", "2020-04-03")
    edited = await client.patch(url, headers=_auth(token), json={"body": "Synthetic body"})
    assert edited.status_code == 200, edited.text


@pytest.mark.asyncio
async def test_unknown_code_system_is_refused_and_never_breaks_a_read(client):
    """An arbitrary system once reached storage (intake), and the next list 500'd."""
    from app.models.record import RecordType
    from app.security.principal import Principal
    from app.services.records import create_record

    token, family, member = await _ctx(client, "bogus-system@example.com")
    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as error:
            await create_record(
                session,
                family_id=uuid.UUID(family),
                member_id=uuid.UUID(member),
                record_type=RecordType.condition,
                title="Synthetic",
                principal=Principal.worker("test"),
                code_system="made-up",
                code="X1",
                code_display="Synthetic",
            )
        assert error.value.detail["code"] == "invalid_record_coding"
        await session.rollback()
    created = await client.post(
        f"/families/{family}/records",
        headers=_auth(token),
        json={
            "member_id": member,
            "record_type": "condition",
            "title": "Synthetic coded",
            "code_system": "icd10",
            "code": "E11",
            "code_display": "Type 2 diabetes mellitus",
        },
    )
    record_id = created.json()["id"]
    # An out-of-band legacy write of an unknown system must not take the list down.
    async with db.SessionLocal() as session:
        await session.execute(
            MedicalRecord.__table__.update()
            .where(MedicalRecord.id == uuid.UUID(record_id))
            .values(code_system="made-up")
        )
        await session.commit()
    listed = await client.get(f"/families/{family}/records", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    assert listed.json()[0]["code_system"] is None
    refused = await client.patch(
        f"/families/{family}/records/{record_id}",
        headers=_auth(token),
        json={"code_system": "made-up", "code": "X", "code_display": "X"},
    )
    assert refused.status_code == 422


def test_intake_drops_an_unknown_system_to_free_text():
    from app.services.intake import _coding

    assert _coding({"code_system": "made-up", "code": "X1"}, "Synthetic") == (None, None, None)
    assert _coding({"code_system": "icd10", "code": "E11"}, "Synthetic") == (
        "icd10",
        "E11",
        "Synthetic",
    )
