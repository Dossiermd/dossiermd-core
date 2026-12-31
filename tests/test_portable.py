"""End-to-end tests for the portable, browsable, re-importable archive."""

from __future__ import annotations

import base64
import datetime
import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import select

from app.security.field_aad import field_aad
from app.services.measurement import decrypt_measurement
from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup
from tests.measurement_helpers import derived_pair
from tests.quota_cases import family_owner
from tests.recent_auth_cases import proof_headers

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGNgAAIAAAUAAen63NgAAAAASUVORK5CYII="
)
DOC = b"%PDF-1.4 fake sleep study report bytes"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title,expected", [("Tree nut allergy", "Z91.018"), ("My custom nut history", "Z91.011")]
)
@pytest.mark.parametrize("private", [False, True])
async def test_portable_new_record_guards_only_exact_legacy_coding(
    client, title, expected, private
):
    token, family, member = await _ctx(client, "catalogue-archive-src@example.com")
    created = await client.post(
        f"/families/{family}/records",
        json={
            "member_id": member,
            "record_type": "allergy",
            "title": "Tree nut allergy",
            "occurred_on": "2020-04-03",
            "code_system": "icd10",
            "code": "Z91.018",
            "code_display": "Tree nut allergy",
            "exclude_from_processing": private,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    blob = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(archive.content)) as source,
        zipfile.ZipFile(blob, "w") as target,
    ):
        for name in source.namelist():
            content = source.read(name)
            if name == "data/records.json":
                records = json.loads(content)
                assert len(records) == 1
                records[0].update(code="Z91.011", title=title)
                content = json.dumps(records).encode()
            target.writestr(name, content)
    target_token, target_family, _ = await _ctx(client, "catalogue-archive-dst@example.com")
    imported = await client.post(
        f"/families/{target_family}/archive/import",
        files={"file": ("archive.zip", blob.getvalue(), "application/zip")},
        headers=_auth(target_token),
    )
    assert imported.status_code == 200, imported.text
    rows = await client.get(f"/families/{target_family}/records", headers=_auth(target_token))
    [row] = rows.json()
    assert row["title"] == title
    assert row["code"] == expected
    assert row["code_system"] == "icd10"
    assert row["code_display"] == "Tree nut allergy"
    assert row["exclude_from_processing"] is private
    assert row["occurred_on"] == "2020-04-03"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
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
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _armed_treatment(client, token, family, member):
    from tests.test_schedule import _enable_treatments_for_family
    from tests.test_treatment import _make

    await _enable_treatments_for_family(family)
    cycle = await _make(
        client,
        token,
        family,
        member,
        started_on=datetime.date.today().isoformat(),
        cycles_planned=3,
        regimen="Synthetic course",
    )
    armed = await client.post(
        f"/families/{family}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert armed.status_code == 201, armed.text
    return cycle["id"]


async def _assert_imported_treatment_usable(client, token, family):
    import app.db as db
    from app.models.treatment import TreatmentCycle
    from tests.test_schedule import _enable_treatments_for_family
    from tests.test_treatment import _events, _web_edit_body

    await _enable_treatments_for_family(family)
    async with db.SessionLocal() as session:
        cycle = (
            await session.scalars(
                select(TreatmentCycle).where(TreatmentCycle.family_id == uuid.UUID(family))
            )
        ).one()
        assert cycle.reminders_armed is True
        cycle_id = str(cycle.id)
    [event] = [e for e in await _events(client, token, family) if e["status"] == "scheduled"]
    patched = await client.patch(
        f"/families/{family}/treatment-cycles/{cycle_id}",
        json={"notes": "Synthetic imported course edit"},
        headers=_auth(token),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["reminders_event_id"] == event["id"]
    [event] = [e for e in await _events(client, token, family) if e["status"] == "scheduled"]
    assert event["treatment_cycle_id"] == cycle_id
    edited = await client.patch(
        f"/families/{family}/events/{event['id']}",
        json=_web_edit_body(event, scheduled_time="09:30"),
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["scheduled_time"] == "09:30"
    assert edited.json()["recurrence_count"] == event["recurrence_count"]
    assert edited.json()["recurrence_until"] == event["recurrence_until"]
    assert len([e for e in await _events(client, token, family) if e["status"] == "scheduled"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "armed,event_status,legacy,expected",
    [
        (True, "scheduled", False, True),
        (False, "scheduled", False, False),
        (True, None, False, True),
        (True, "scheduled", True, True),
        (True, "completed", True, False),
        (True, "cancelled", True, False),
        (True, "missed", True, False),
        (True, None, True, False),
    ],
)
async def test_treatment_archive_preserves_arming_or_infers_legacy_intent(
    client, armed, event_status, legacy, expected
):
    import app.db as db
    from app.models.treatment import TreatmentCycle

    token, family, member = await _ctx(client, "treatment-archive-src@example.com")
    cycle_id = await _armed_treatment(client, token, family, member)
    async with db.SessionLocal() as session:
        cycle = await session.get(TreatmentCycle, uuid.UUID(cycle_id))
        cycle.reminders_armed = armed
        await session.commit()
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    blob = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(archive.content)) as source,
        zipfile.ZipFile(blob, "w") as target,
    ):
        cycles = json.loads(source.read("data/treatment_cycles.json"))
        assert cycles[0]["reminders_armed"] is armed
        for name in source.namelist():
            content = source.read(name)
            if name == "data/treatment_cycles.json" and legacy:
                cycles[0].pop("reminders_armed")
                content = json.dumps(cycles).encode()
            if name == "data/events.json":
                events = json.loads(content) if event_status is not None else []
                for event in events:
                    event["status"] = event_status
                content = json.dumps(events).encode()
            target.writestr(name, content)
    token2, family2, _ = await _ctx(client, "treatment-archive-dst@example.com")
    imported = await client.post(
        f"/families/{family2}/archive/import",
        files={"file": ("archive.zip", blob.getvalue(), "application/zip")},
        headers=_auth(token2),
    )
    assert imported.status_code == 200, imported.text
    async with db.SessionLocal() as session:
        cycle = (
            await session.scalars(
                select(TreatmentCycle).where(TreatmentCycle.family_id == uuid.UUID(family2))
            )
        ).one()
        assert cycle.reminders_armed is expected
    if expected and event_status == "scheduled":
        await _assert_imported_treatment_usable(client, token2, family2)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["move-out", "graduation", "leave-copy"])
async def test_treatment_arming_survives_person_copy_paths(client, path, *, mail):
    from tests.test_graduation import _add_member, _graduation_invite
    from tests.test_scaling_moveout import _claim_teen

    token, family, _ = await _ctx(client, "treatment-copy-owner@example.com")
    if path == "graduation":
        member = (await _add_member(client, token, family, "Synthetic adult"))["id"]
    else:
        subject, member, _ = await _claim_teen(client, token, family, mail=mail)
    await _armed_treatment(client, token, family, member)
    if path == "move-out":
        moved = await client.post(
            f"/families/{family}/members/{member}/move-out",
            json={"create_connection": False, "password": "correct horse battery staple"},
            headers=_auth(subject),
        )
        assert moved.status_code == 200, moved.text
        destination = moved.json()["new_family_id"]
    elif path == "graduation":
        invite = await _graduation_invite(
            client, token, family, member, "treatment-graduate@example.com"
        )
        assert invite.status_code == 201, invite.text
        graduated = await complete_invite_signup(
            client,
            mail,
            path="/auth/register-and-graduate",
            body={
                "acceptance": valid_acceptance(),
                "token": invite.json()["token"],
                "password": "correct horse battery staple",
                "country": "GB",
            },
        )
        assert graduated.status_code == 201, graduated.text
        subject = graduated.json()["access_token"]
        destination = (await client.get("/me", headers=_auth(subject))).json()["units"][0]["id"]
    else:
        left = await client.post(
            f"/families/{family}/leave",
            json={
                "stays": "nothing",
                "take_copy": True,
                "password": "correct horse battery staple",
            },
            headers=_auth(subject),
        )
        assert left.status_code == 202, left.text
        destination = left.json()["copy_family_id"]
    await _assert_imported_treatment_usable(client, subject, destination)


async def _seed(client, token, unit_id, self_id):
    h = _auth(token)
    # a relative
    await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Mum", "relationship_label": "Mother", "sex": "female"},
        headers=h,
    )
    await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "condition",
            "title": "Asthma",
            "body": "mild, exercise-induced",
            "is_hereditary": True,
        },
        headers=h,
    )
    await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 80.4},
        headers=h,
    )
    # a per-person reference range override
    await client.put(
        f"/families/{unit_id}/metric-ranges",
        json={
            "member_id": self_id,
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "low": 4.0,
            "high": 7.5,
            "target": 5.5,
        },
        headers=h,
    )
    # a blood-pressure range with a diastolic band, and a favourited series (round trip)
    await client.put(
        f"/families/{unit_id}/metric-ranges",
        json={
            "member_id": self_id,
            "metric_type": "blood_pressure",
            "unit": "mmHg",
            "low": 95,
            "high": 125,
            "value2_low": 62,
            "value2_high": 82,
        },
        headers=h,
    )
    await client.put(
        f"/families/{unit_id}/metric-ranges/favorite",
        json={"member_id": self_id, "metric_type": "blood_pressure", "favorite": True},
        headers=h,
    )
    # an ad-hoc insulin dose + a chart annotation
    await client.post(
        f"/families/{unit_id}/doses",
        json={
            "member_id": self_id,
            "name": "Insulin (rapid)",
            "amount": 8,
            "unit": "units",
            "kind": "insulin",
        },
        headers=h,
    )
    await client.post(
        f"/families/{unit_id}/measurement-annotations",
        json={
            "member_id": self_id,
            "metric_type": "blood_glucose",
            "at": "2026-06-01T09:00:00Z",
            "note": "Started insulin",
        },
        headers=h,
    )
    await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": self_id,
            "event_type": "appointment",
            "title": "GP review",
            "scheduled_for": datetime.date.today().isoformat(),
        },
        headers=h,
    )
    await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": self_id, "document_type": "sleep_study"},
        files={"file": ("study.pdf", DOC, "application/pdf")},
        headers=h,
    )
    await client.post(
        f"/families/{unit_id}/workout-sessions",
        json={
            "member_id": self_id,
            "performed_on": datetime.date.today().isoformat(),
            "activity_type": "strength_training",
            "title": "Push day",
            "duration_min": 42,
            "exercises": [
                {
                    "name": "Bench Press",
                    "measurement_type": "weight_reps",
                    "sets": [
                        {"set_type": "warmup", "completed": True, "weight": 40, "reps": 8},
                        {"set_type": "working", "completed": True, "weight": 60, "reps": 5},
                    ],
                }
            ],
        },
        headers=h,
    )
    await client.post(
        f"/families/{unit_id}/workout-routines",
        json={
            "name": "Push day",
            "activity_type": "strength_training",
            "exercises": [
                {
                    "name": "Bench Press",
                    "measurement_type": "weight_reps",
                    "sets": [{"set_type": "working", "weight": 60, "reps": 5}],
                }
            ],
        },
        headers=h,
    )
    # A medication (kind=medication) — must NOT re-import as a plain supplement.
    await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": self_id,
            "kind": "medication",
            "name": "Metformin",
            "dose": 500,
            "dose_unit": "mg",
            "frequency": "twice_daily",
            "route": "oral",
            "prescriber": "Dr Smith",
        },
        headers=h,
    )
    # A supplement with structured identity — class + FDA UNII must round-trip.
    await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": self_id,
            "name": "Nattokinase",
            "frequency": "daily",
            "unii_code": "H81695M5OP",
            "unii_display": "Nattokinase",
        },
        headers=h,
    )
    # A scan collection (study) holding one slice — the grouping must survive.
    await client.post(
        f"/families/{unit_id}/collections",
        data={"member_id": self_id, "name": "Knee MRI", "document_type": "imaging"},
        files={"files": ("slice1.dcm", DOC, "application/dicom")},
        headers=h,
    )
    # A menstrual-cycle log (Tier-1: flow/symptoms/mood/notes).
    await client.post(
        f"/families/{unit_id}/cycle-logs",
        json={
            "member_id": self_id,
            "logged_on": datetime.date.today().isoformat(),
            "flow": "medium",
            "symptoms": ["cramps", "headache"],
            "mood": "tired",
            "notes": "day 1",
            "bbt": 36.55,
            "lh_test": "negative",
            "cervical_mucus": "creamy",
            "sexual_activity": "protected",
            "exclude_from_processing": True,
        },
        headers=h,
    )
    # A daily check-in (Tier-1: stress scale + toggles) for the trigger engine.
    await client.post(
        f"/families/{unit_id}/daily-checkins",
        json={
            "member_id": self_id,
            "logged_on": datetime.date.today().isoformat(),
            "stress": 4,
            "toggles": {"alcohol": True, "skipped_meals": False},
            "notes": "long day",
        },
        headers=h,
    )
    # An active-stand test (Tier-1: supine/standing HR + symptoms) for POTS monitoring.
    await client.post(
        f"/families/{unit_id}/stand-tests",
        json={
            "member_id": self_id,
            "taken_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
            "supine_hr": 68,
            "readings": [{"minute": 1, "hr": 98}, {"minute": 3, "hr": 105}],
            "symptoms": ["lightheaded"],
            "salt": True,
            "fluids": False,
            "notes": "morning test",
        },
        headers=h,
    )
    # A cycle preference (Tier-0): expected lengths, and contraception that stops ovulation.
    await client.put(
        f"/families/{unit_id}/cycle-preference?member_id={self_id}",
        json={
            "expected_cycle_length": 30,
            "expected_period_length": 6,
            "suppresses_ovulation": True,
        },
        headers=h,
    )
    await client.put(
        f"/families/{unit_id}/members/{self_id}/photo",
        files={"file": ("me.png", PNG, "image/png")},
        headers=h,
    )
    # A night of sleep (Tier-1: times/quality/journal).
    await client.post(
        f"/families/{unit_id}/sleep-entries",
        json={
            "member_id": self_id,
            "night_of": datetime.date.today().isoformat(),
            "quality": 4,
            "duration_min": 431,
            "awakenings": 2,
            "journal": "woke at 3am",
        },
        headers=h,
    )
    # A food-diary entry (Tier-1: name + already-scaled nutrients).
    await client.post(
        f"/families/{unit_id}/food-entries",
        json={
            "member_id": self_id,
            "logged_on": datetime.date.today().isoformat(),
            "meal": "breakfast",
            "name": "Porridge",
            "brand": "Oatly",
            "quantity": 1.5,
            "serving_unit": "bowl",
            "nutrients": {"calories": 320, "protein_g": 11, "iron_mg": 2.4},
        },
        headers=h,
    )
    # Daily nutrition targets + a reusable meal (Tier-0).
    await client.put(
        f"/families/{unit_id}/nutrition-goal?member_id={self_id}",
        json={
            "calorie_target": 2300,
            "protein_g": 150,
            "carbs_g": 220,
            "fat_g": 70,
            "water_target_ml": 2500,
            "dri_preset": "eu",
            "nutrient_targets": {"iron_mg": 12},
        },
        headers=h,
    )
    await client.post(
        f"/families/{unit_id}/meal-presets",
        json={
            "member_id": self_id,
            "name": "Usual breakfast",
            "meal": "breakfast",
            "items": "2 eggs, toast",
            "nutrients": {"calories": 450, "protein_g": 24},
        },
        headers=h,
    )
    # A pregnancy + one kick session on it (the log must re-link to the imported pregnancy).
    preg = (
        await client.post(
            f"/families/{unit_id}/pregnancies",
            json={
                "member_id": self_id,
                "due_date": "2026-12-01",
                "last_period_date": "2026-02-24",
                "started_on": "2026-03-01",
                "notes": "twins",
            },
            headers=h,
        )
    ).json()
    await client.post(
        f"/families/{unit_id}/pregnancy-logs",
        json={
            "pregnancy_id": preg["id"],
            "kind": "kick_session",
            "started_at": "2026-06-01T20:00:00Z",
            "ended_at": "2026-06-01T21:00:00Z",
            "count": 12,
            "notes": "after dinner",
        },
        headers=h,
    )
    # An administered vaccine dose (Tier-1: lot/provider/site).
    await client.post(
        f"/families/{unit_id}/immunizations",
        json={
            "member_id": self_id,
            "vaccine_code": "mmr",
            "dose_number": 2,
            "given_on": "2026-05-04",
            "brand": "Rotarix",
            "lot": "LOT-42X",
            "provider": "City Clinic",
            "site": "left arm",
        },
        headers=h,
    )
    # A journal entry (Tier-1: the diary text + mood + tags).
    await client.put(
        f"/families/{unit_id}/journal-entries",
        json={
            "member_id": self_id,
            "entry_date": datetime.date.today().isoformat(),
            "text": "Felt good after the walk.",
            "mood": 4,
            "tags": ["exercise", "outdoors"],
        },
        headers=h,
    )
    # Social history (the most sensitive payload in the product — it rides the owner's
    # own export, re-encrypted under the target unit's key).
    await client.put(
        f"/families/{unit_id}/members/{self_id}/social-history",
        json={
            "smoking_status": "former",
            "smoking_quit_date": "2020-01-15",
            "cigarettes_per_day": 15,
            "alcohol_units_per_week": 6,
        },
        headers=h,
    )
    # Weight + weekly training targets (Tier-0 goals).
    await client.put(
        f"/families/{unit_id}/members/{self_id}/weight-goal",
        json={"target_value": 75.0, "unit": "kg", "start_value": 80.4, "active": True},
        headers=h,
    )
    await client.put(
        f"/families/{unit_id}/workout-goal?member_id={self_id}",
        json={
            "weekly_sessions_target": 4,
            "weekly_active_minutes_target": 210,
            "weekly_sets_target": 60,
            "resting_hr": 54,
        },
        headers=h,
    )


@pytest.mark.asyncio
async def test_archive_is_browsable_and_complete(client):
    token, unit_id, self_id = await _ctx(client, "arch@example.com")
    await _seed(client, token, unit_id, self_id)

    r = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/zip"

    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())
    for expected in (
        "manifest.json",
        "README.md",
        "index.html",
        "data/members.json",
        "data/records.json",
        "data/measurements.json",
        "data/metric_ranges.json",
        "data/events.json",
        "data/documents.json",
        "data/workouts.json",
        "data/workout_routines.json",
        "data/cycle_logs.json",
        "data/daily_checkins.json",
        "data/stand_tests.json",
        "fhir/bundle.json",
        # The offline viewer app + this archive's data, alongside (never instead of) data/.
        "viewer/app.js",
        "viewer/app.css",
        "viewer/viewer-manifest.json",
        "viewer/data/boot.js",
    ):
        assert expected in names, f"missing {expected}"
    assert any(n.startswith("documents/") and not n.endswith("/") for n in names)
    assert any(n.startswith("photos/") for n in names)

    # index.html loads the viewer app + this archive's boot payload, and is titled for
    # the family (nothing is embedded inline any more).
    index = z.read("index.html").decode()
    assert 'src="viewer/data/boot.js"' in index
    assert 'src="viewer/app.js"' in index
    assert "<title>Unit</title>" in index
    # The raw document bytes are present verbatim.
    doc_path = next(n for n in names if n.startswith("documents/"))
    assert z.read(doc_path) == DOC


@pytest.mark.asyncio
async def test_archive_round_trips_into_another_unit(client):
    token, unit_id, self_id = await _ctx(client, "src@example.com")
    await _seed(client, token, unit_id, self_id)
    archive = (
        await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).content

    # Import into a fresh, separate unit.
    token2, unit2, _ = await _ctx(client, "dst@example.com")
    h2 = _auth(token2)
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h2,
    )
    assert imp.status_code == 200, imp.text
    counts = imp.json()["counts"]
    assert counts["members"] >= 2
    assert counts["records"] == 1
    assert counts["measurements"] == 1
    assert counts["metric_ranges"] == 2
    assert counts["events"] == 1
    assert counts["documents"] == 2  # the sleep study + the MRI slice in the collection
    assert counts["collections"] == 1
    assert counts["photos"] == 1
    assert counts["workouts"] == 1

    # The imported, re-encrypted data decrypts correctly in the new unit.
    recs = (await client.get(f"/families/{unit2}/records", headers=h2)).json()
    assert any(r["title"] == "Asthma" for r in recs)

    meas = (
        await client.get(
            f"/families/{unit2}/measurements", params={"metric_type": "weight"}, headers=h2
        )
    ).json()
    assert [m["value"] for m in meas] == [80.4]

    # The per-person reference range round-tripped, remapped to the new member.
    ranges = (await client.get(f"/families/{unit2}/metric-ranges", headers=h2)).json()
    assert len(ranges) == 2
    by_metric = {r["metric_type"]: r for r in ranges}
    glucose = by_metric["blood_glucose"]
    assert glucose["low"] == 4.0 and glucose["high"] == 7.5 and glucose["target"] == 5.5
    assert glucose["favorite"] is False
    # The diastolic band and the favourite survive export -> import.
    bp = by_metric["blood_pressure"]
    assert (bp["low"], bp["high"]) == (95, 125)
    assert (bp["value2_low"], bp["value2_high"]) == (62, 82)
    assert bp["favorite"] is True

    # The ad-hoc dose + chart annotation round-tripped (Tier-1, re-encrypted).
    assert counts["doses"] == 1
    assert counts["annotations"] == 1
    doses = (await client.get(f"/families/{unit2}/doses", headers=h2)).json()
    assert doses and doses[0]["name"] == "Insulin (rapid)" and doses[0]["amount"] == 8
    anns = (await client.get(f"/families/{unit2}/measurement-annotations", headers=h2)).json()
    assert anns and anns[0]["note"] == "Started insulin"

    docs = (await client.get(f"/families/{unit2}/documents", headers=h2)).json()
    assert len(docs) == 2
    content = (
        await client.get(f"/families/{unit2}/documents/{docs[0]['id']}/content", headers=h2)
    ).content
    assert content == DOC

    # The medication round-tripped as a medication (kind preserved), with route/prescriber.
    meds = (
        await client.get(
            f"/families/{unit2}/supplements", params={"kind": "medication"}, headers=h2
        )
    ).json()
    assert len(meds) == 1
    assert meds[0]["name"] == "Metformin" and meds[0]["route"] == "oral"
    assert meds[0]["prescriber"] == "Dr Smith"

    # The supplement's structured identity (class = Tier-0 column; UNII code/display = Tier-1
    # payload) survived re-encryption under the new unit's key.
    supps = (
        await client.get(
            f"/families/{unit2}/supplements", params={"kind": "supplement"}, headers=h2
        )
    ).json()
    natto = next(s for s in supps if s["name"] == "Nattokinase")
    assert natto["supplement_class"] == "enzyme"
    assert natto["code_system"] == "unii" and natto["unii_code"] == "H81695M5OP"
    assert natto["unii_display"] == "Nattokinase"

    # The scan collection round-tripped and still groups its slice.
    colls = (await client.get(f"/families/{unit2}/collections", headers=h2)).json()
    assert len(colls) == 1 and colls[0]["name"] == "Knee MRI"
    assert colls[0]["document_count"] == 1

    # Photo round-tripped onto the imported "self" representation.
    members = (await client.get(f"/families/{unit2}/members", headers=h2)).json()
    with_photo = [m for m in members if m["has_photo"]]
    assert len(with_photo) == 1
    photo = (
        await client.get(f"/families/{unit2}/members/{with_photo[0]['id']}/photo", headers=h2)
    ).content
    assert photo == PNG

    # The workout round-tripped: session, its exercise (name is Tier-1), and the sets'
    # encrypted numbers all decrypt in the new unit.
    wos = (await client.get(f"/families/{unit2}/workout-sessions", headers=h2)).json()
    assert len(wos) == 1
    assert wos[0]["title"] == "Push day"
    # The retrospective duration_min payload key rides the archive too.
    assert wos[0]["duration_min"] == 42
    ex = wos[0]["exercises"]
    assert len(ex) == 1 and ex[0]["name"] == "Bench Press"
    working = [s for s in ex[0]["sets"] if s["set_type"] == "working"]
    assert working and working[0]["weight"] == 60 and working[0]["reps"] == 5

    # The routine template round-tripped too.
    assert counts["workout_routines"] == 1
    routines = (await client.get(f"/families/{unit2}/workout-routines", headers=h2)).json()
    assert len(routines) == 1 and routines[0]["name"] == "Push day"
    assert routines[0]["exercises"][0]["sets"][0]["weight"] == 60

    # The cycle log round-tripped (Tier-1, re-encrypted under the new unit's key).
    assert counts["cycle_logs"] == 1
    cyc = (await client.get(f"/families/{unit2}/cycle-logs", headers=h2)).json()
    assert len(cyc) == 1
    assert cyc[0]["flow"] == "medium" and cyc[0]["notes"] == "day 1"
    assert set(cyc[0]["symptoms"]) == {"cramps", "headache"}
    # The fertility-awareness fields survive the round-trip too.
    assert cyc[0]["bbt"] == 36.55 and cyc[0]["lh_test"] == "negative"
    assert cyc[0]["cervical_mucus"] == "creamy"
    # …and so does the "Keep private" mark. A restore that silently un-marked a private day
    # would push it back into every egress path.
    assert cyc[0]["exclude_from_processing"] is True

    # The cycle preference (Tier-0) round-tripped, remapped to the new member. Losing
    # suppresses_ovulation would draw a fertile window for someone who has none.
    assert counts["cycle_preferences"] == 1
    imp_member = cyc[0]["member_id"]
    pref = (
        await client.get(f"/families/{unit2}/cycle-preference?member_id={imp_member}", headers=h2)
    ).json()
    assert pref["expected_cycle_length"] == 30 and pref["expected_period_length"] == 6
    assert pref["suppresses_ovulation"] is True

    # The daily check-in round-tripped (Tier-1 stress/toggles, re-encrypted).
    assert counts["daily_checkins"] == 1
    checkins = (await client.get(f"/families/{unit2}/daily-checkins", headers=h2)).json()
    assert len(checkins) == 1
    assert checkins[0]["stress"] == 4
    # Only truthy toggles are retained (the check-in drops false ones); the archive
    # round-trips whatever was stored.
    assert checkins[0]["toggles"] == {"alcohol": True}
    assert checkins[0]["notes"] == "long day"

    # The active-stand test round-tripped (Tier-1 readings/symptoms), delta re-derived.
    assert counts["stand_tests"] == 1
    stands = (await client.get(f"/families/{unit2}/stand-tests", headers=h2)).json()
    assert len(stands) == 1
    assert stands[0]["supine_hr"] == 68
    assert [r["hr"] for r in stands[0]["readings"]] == [98, 105]
    assert stands[0]["symptoms"] == ["lightheaded"]
    assert stands[0]["salt"] is True and stands[0]["fluids"] is False
    assert stands[0]["peak_delta"] == 37  # 105 − 68

    # Every domain the archive learned to carry landed exactly once (the coverage gap that
    # used to make these silently fall out of an export/import round trip).
    for key in (
        "sleep_entries",
        "food_entries",
        "nutrition_goals",
        "meal_presets",
        "pregnancies",
        "pregnancy_logs",
        "immunizations",
        "journal_entries",
        "social_histories",
        "weight_goals",
        "workout_goals",
    ):
        assert counts[key] == 1, (key, counts[key])

    # …and their content decrypts under the NEW unit's key, not just their row counts.
    sleep = (await client.get(f"/families/{unit2}/sleep-entries", headers=h2)).json()
    assert len(sleep) == 1
    assert sleep[0]["quality"] == 4 and sleep[0]["duration_min"] == 431
    assert sleep[0]["awakenings"] == 2 and sleep[0]["journal"] == "woke at 3am"

    foods = (await client.get(f"/families/{unit2}/food-entries", headers=h2)).json()
    assert len(foods) == 1
    assert foods[0]["name"] == "Porridge" and foods[0]["brand"] == "Oatly"
    assert foods[0]["meal"] == "breakfast" and foods[0]["quantity"] == 1.5
    assert foods[0]["serving_unit"] == "bowl"
    assert foods[0]["nutrients"]["calories"] == 320
    assert foods[0]["nutrients"]["iron_mg"] == 2.4  # a micronutrient rides too

    goal = (
        await client.get(
            f"/families/{unit2}/nutrition-goal", params={"member_id": imp_member}, headers=h2
        )
    ).json()
    assert goal["calorie_target"] == 2300 and goal["water_target_ml"] == 2500
    assert goal["dri_preset"] == "eu" and goal["nutrient_targets"] == {"iron_mg": 12}

    presets = (await client.get(f"/families/{unit2}/meal-presets", headers=h2)).json()
    assert len(presets) == 1 and presets[0]["name"] == "Usual breakfast"
    assert presets[0]["items"] == "2 eggs, toast"
    assert presets[0]["nutrients"]["calories"] == 450

    # The pregnancy round-tripped with its Tier-1 note, and its kick session re-linked to
    # the freshly-imported pregnancy (not the source unit's id).
    pregs = (await client.get(f"/families/{unit2}/pregnancies", headers=h2)).json()
    assert len(pregs) == 1
    assert pregs[0]["due_date"] == "2026-12-01" and pregs[0]["notes"] == "twins"
    plogs = (
        await client.get(
            f"/families/{unit2}/pregnancy-logs",
            params={"pregnancy_id": pregs[0]["id"]},
            headers=h2,
        )
    ).json()
    assert len(plogs) == 1
    assert plogs[0]["kind"] == "kick_session" and plogs[0]["count"] == 12
    assert plogs[0]["notes"] == "after dinner"

    imms = (await client.get(f"/families/{unit2}/immunizations", headers=h2)).json()
    assert len(imms) == 1
    assert imms[0]["vaccine_code"] == "mmr" and imms[0]["dose_number"] == 2
    assert imms[0]["given_on"] == "2026-05-04"
    assert imms[0]["brand"] == "Rotarix"
    assert imms[0]["lot"] == "LOT-42X" and imms[0]["provider"] == "City Clinic"

    entries = (
        await client.get(
            f"/families/{unit2}/journal-entries", params={"member_id": imp_member}, headers=h2
        )
    ).json()
    assert len(entries) == 1
    # The words stay sealed to their author's device; another login's copy can't open them.
    assert entries[0]["text"] == "" and entries[0]["encrypted_text"]
    assert entries[0]["mood"] == 4 and entries[0]["tags"] == ["exercise", "outdoors"]

    social = (
        await client.get(f"/families/{unit2}/members/{imp_member}/social-history", headers=h2)
    ).json()
    assert social["smoking_status"] == "former"
    assert social["smoking_quit_date"] == "2020-01-15"
    assert social["cigarettes_per_day"] == 15 and social["alcohol_units_per_week"] == 6

    wgoal = (
        await client.get(f"/families/{unit2}/members/{imp_member}/weight-goal", headers=h2)
    ).json()
    assert wgoal["target_value"] == 75.0 and wgoal["start_value"] == 80.4

    tgoal = (
        await client.get(
            f"/families/{unit2}/workout-goal", params={"member_id": imp_member}, headers=h2
        )
    ).json()
    assert tgoal["weekly_sessions_target"] == 4
    assert tgoal["weekly_active_minutes_target"] == 210
    assert tgoal["weekly_sets_target"] == 60 and tgoal["resting_hr"] == 54


@pytest.mark.asyncio
async def test_event_recurrence_detail_round_trips(client):
    """The whole recurrence rule survives export → import, not just "every N units".

    A weekday-limited series that ends on a date, and an assessment re-take carrying its
    instrument, used to come back as plain repeats — and since the archive IS the move-out
    transport, that silently rewrote a schedule the source family no longer had.
    """
    token, unit_id, self_id = await _ctx(client, "evrec@example.com")
    h = _auth(token)
    start = datetime.date.today() + datetime.timedelta(days=1)
    weekly = await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": self_id,
            "event_type": "test",
            "title": "Physio",
            "scheduled_for": start.isoformat(),
            "recurrence_interval": 1,
            "recurrence_unit": "week",
            "recurrence_weekdays": "0,2,4",
            "recurrence_until": (start + datetime.timedelta(days=60)).isoformat(),
        },
        headers=h,
    )
    assert weekly.status_code == 201, weekly.text
    retake = await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": self_id,
            "event_type": "assessment",
            "title": "Re-take PHQ-9",
            "scheduled_for": start.isoformat(),
            "recurrence_interval": 3,
            "recurrence_unit": "month",
            "recurrence_count": 4,
            "questionnaire_key": "phq9",
        },
        headers=h,
    )
    assert retake.status_code == 201, retake.text
    for title, is_reminder in (("Do the stretches", True), ("Support group", False)):
        r = await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "other",
                "is_reminder": is_reminder,
                "title": title,
                "scheduled_for": start.isoformat(),
            },
            headers=h,
        )
        assert r.status_code == 201, r.text
        if is_reminder:
            r = await client.patch(
                f"/families/{unit_id}/events/{r.json()['id']}", json={"remind": False}, headers=h
            )
            assert r.status_code == 200, r.text

    archive = (
        await client.get(
            f"/families/{unit_id}/archive", headers=await proof_headers(client, h, unit_id)
        )
    ).content
    token2, unit2, _ = await _ctx(client, "evrec-dst@example.com")
    h2 = _auth(token2)
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h2,
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["counts"]["events"] == 4

    events = (
        await client.get(f"/families/{unit2}/events", params={"include_off": True}, headers=h2)
    ).json()
    assert [e["title"] for e in events if not e["remind"]] == ["Do the stretches"]
    assert {e["title"]: e["is_reminder"] for e in events} == {
        "Physio": False,
        "Re-take PHQ-9": True,
        "Do the stretches": True,
        "Support group": False,
    }
    physio = next(e for e in events if e["title"] == "Physio")  # decrypts under the new key
    assert physio["recurrence_weekdays"] == "0,2,4"
    assert physio["recurrence_until"] == (start + datetime.timedelta(days=60)).isoformat()

    phq = next(e for e in events if e["title"] == "Re-take PHQ-9")
    assert phq["recurrence_count"] == 4
    assert phq["questionnaire_key"] == "phq9"


@pytest.mark.asyncio
async def test_older_archive_without_the_new_files_still_imports(client):
    """Version tolerance: an archive written before a resource existed has no
    ``data/<key>.json`` for it. The importer must read what's there and report 0 for the
    rest — never crash — or every previously-downloaded archive becomes unimportable."""
    token, unit_id, self_id = await _ctx(client, "oldarc@example.com")
    await _seed(client, token, unit_id, self_id)
    archive = (
        await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).content

    new_keys = (
        "sleep_entries",
        "food_entries",
        "nutrition_goals",
        "meal_presets",
        "pregnancies",
        "pregnancy_logs",
        "immunizations",
        "journal_entries",
        "social_histories",
        "weight_goals",
        "workout_goals",
    )
    stripped = {f"data/{k}.json" for k in new_keys}
    src = zipfile.ZipFile(io.BytesIO(archive))
    assert stripped <= set(src.namelist())  # a current archive carries them all
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for info in src.infolist():
            if info.filename not in stripped:
                out.writestr(info.filename, src.read(info.filename))
    assert not stripped & set(zipfile.ZipFile(io.BytesIO(buf.getvalue())).namelist())

    token2, unit2, _ = await _ctx(client, "oldarc-dst@example.com")
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", buf.getvalue(), "application/zip")},
        headers=_auth(token2),
    )
    assert imp.status_code == 200, imp.text
    counts = imp.json()["counts"]
    assert counts["records"] == 1  # the rest of the archive still imported
    for key in new_keys:
        assert counts[key] == 0, (key, counts[key])


@pytest.mark.asyncio
async def test_older_archive_metric_ranges_without_diastolic_or_favourite_still_import(client):
    """An archive written before ``value2_low``/``value2_high``/``favorite`` existed carries
    metric-range rows without those keys. They import as no diastolic band, not a favourite."""
    token, unit_id, self_id = await _ctx(client, "oldrange@example.com")
    await _seed(client, token, unit_id, self_id)
    archive = (
        await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).content
    src = zipfile.ZipFile(io.BytesIO(archive))
    rows = json.loads(src.read("data/metric_ranges.json"))
    assert any(r.get("value2_low") is not None for r in rows)  # a current archive has them
    assert any(r.get("favorite") for r in rows)
    old = [
        {k: v for k, v in r.items() if k not in ("value2_low", "value2_high", "favorite")}
        for r in rows
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for info in src.infolist():
            data = (
                json.dumps(old).encode()
                if info.filename == "data/metric_ranges.json"
                else src.read(info.filename)
            )
            out.writestr(info.filename, data)

    token2, unit2, _ = await _ctx(client, "oldrange-dst@example.com")
    h2 = _auth(token2)
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", buf.getvalue(), "application/zip")},
        headers=h2,
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["counts"]["metric_ranges"] == len(rows)
    got = (await client.get(f"/families/{unit2}/metric-ranges", headers=h2)).json()
    assert len(got) == len(rows)
    for r in got:
        assert (r["value2_low"], r["value2_high"], r["favorite"]) == (None, None, False)
    bp = next(r for r in got if r["metric_type"] == "blood_pressure")
    assert (bp["low"], bp["high"]) == (95, 125)  # the systolic band itself survived


@pytest.mark.asyncio
async def test_legacy_food_payload_survives_the_round_trip(client):
    """A diary entry stored before the micronutrients joined ``NUTRIENTS`` has no
    ``iron_mg``/``vitamin_*`` keys at all. The archive must keep "absent" absent-shaped (0),
    never write an explicit null: ``FoodEntryOut.nutrients`` is all floats, so one null
    nutrient would 500 the ENTIRE ``GET /food-entries`` response, not just that row."""
    import app.db as _appdb
    from app.models.nutrition import Meal
    from app.security.principal import Principal
    from app.services.nutrition import create_food_entry

    token, unit_id, self_id = await _ctx(client, "legacyfood@example.com")
    # Written at the service level on purpose — the current API always fills every nutrient,
    # so only a pre-micronutrient payload shape reproduces this.
    async with _appdb.SessionLocal() as session:
        await create_food_entry(
            session,
            family_id=uuid.UUID(unit_id),
            member_id=uuid.UUID(self_id),
            logged_on=datetime.date.today(),
            meal=Meal.lunch,
            payload={
                "name": "Legacy soup",
                "brand": None,
                "quantity": 1,
                "serving_unit": "bowl",
                "nutrients": {"calories": 120, "protein_g": 4},
            },
            principal=Principal.worker("legacy-seed"),
        )
        await session.commit()

    archive = (
        await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).content
    token2, unit2, _ = await _ctx(client, "legacyfood-dst@example.com")
    h2 = _auth(token2)
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h2,
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["counts"]["food_entries"] == 1

    resp = await client.get(f"/families/{unit2}/food-entries", headers=h2)
    assert resp.status_code == 200, resp.text
    rows = resp.json()
    assert len(rows) == 1 and rows[0]["name"] == "Legacy soup"
    assert rows[0]["nutrients"]["calories"] == 120
    assert rows[0]["nutrients"]["iron_mg"] == 0  # missing in the source, 0 — never null


def test_every_family_scoped_model_is_archived_or_excluded():
    """Sibling of the backup coverage guard: a new family-scoped domain must be either
    carried by the portable archive or excluded on purpose, with a reason."""
    from app.export.portable import ARCHIVE_EXCLUDED_TABLES, ARCHIVE_TABLES
    from app.models.base import Base

    covered = set(ARCHIVE_TABLES)
    excluded = set(ARCHIVE_EXCLUDED_TABLES)
    assert not covered & excluded, "a table can't be both covered and excluded"

    family_scoped = {
        m.class_.__tablename__
        for m in Base.registry.mappers
        if "family_id" in {c.key for c in m.columns}
    }
    mapped_tables = {m.local_table.name for m in Base.registry.mappers}
    missing = family_scoped - covered - excluded
    assert not missing, (
        f"family-scoped table(s) {sorted(missing)} are neither in ARCHIVE_TABLES nor in "
        "ARCHIVE_EXCLUDED_TABLES (app/export/portable.py). Add them to the portable "
        "archive (export + import + _DATA_KEYS), or add an explicit exclusion with the "
        "reason — data must not silently fall out of the user's own export."
    )
    stale = excluded - mapped_tables
    assert not stale, (
        f"ARCHIVE_EXCLUDED_TABLES names table(s) that no longer exist: {sorted(stale)}"
    )


def test_archive_exclusion_guard_rejects_a_nonexistent_table(monkeypatch):
    from app.export.portable import ARCHIVE_EXCLUDED_TABLES

    fixture_table = "nonexistent_fixture_table"
    monkeypatch.setitem(ARCHIVE_EXCLUDED_TABLES, fixture_table, "fixture")

    with pytest.raises(AssertionError, match="no longer exist") as exc_info:
        test_every_family_scoped_model_is_archived_or_excluded()
    assert fixture_table in str(exc_info.value)


def test_archive_exclusion_guard_still_requires_every_family_table(monkeypatch):
    from app.export.portable import ARCHIVE_EXCLUDED_TABLES

    monkeypatch.delitem(ARCHIVE_EXCLUDED_TABLES, "memberships")

    with pytest.raises(AssertionError, match="neither in ARCHIVE_TABLES") as exc_info:
        test_every_family_scoped_model_is_archived_or_excluded()
    assert "memberships" in str(exc_info.value)


def test_archive_registry_matches_data_keys():
    from app.export.portable import _DATA_KEYS, ARCHIVE_TABLES

    unknown = set(ARCHIVE_TABLES.values()) - set(_DATA_KEYS)
    assert not unknown, f"ARCHIVE_TABLES points at non-existent archive file(s): {sorted(unknown)}"


@pytest.mark.asyncio
@pytest.mark.parametrize("exporter", ["author-a", "author-b", "cli"])
async def test_readable_json_and_fhir_exclude_all_assistant_history(client, mail, exporter):
    import base64

    from app import db
    from app.security.principal import Principal
    from tests.test_scaling_backup import seed_assistant_export_case

    author, other, family, sentinels, ciphertexts = await seed_assistant_export_case(client, mail)
    for fmt in ("json", "fhir"):
        if exporter == "cli":
            from app.export.exporter import export_family

            async with db.SessionLocal() as session:
                data = await export_family(
                    session, uuid.UUID(family), Principal.worker("cli"), fmt=fmt
                )
            text = json.dumps(data)
        else:
            response = await client.get(
                f"/families/{family}/export?fmt={fmt}",
                headers=await proof_headers(
                    client, _auth(other if exporter == "author-b" else author), family
                ),
            )
            assert response.status_code == 200, response.text
            text = response.text
        assert "PERMITTED_ORIGINAL_RECORD" in text
        for value in (*sentinels, *(base64.b64encode(value).decode() for value in ciphertexts)):
            assert value not in text
        for table in (
            "assistant_threads",
            "assistant_messages",
            "assistant_thread_subjects",
            "assistant_thread_sources",
        ):
            assert table not in text


@pytest.mark.asyncio
async def test_import_rejects_non_archive(client):
    token, unit_id, _ = await _ctx(client, "bad@example.com")
    bad = await client.post(
        f"/families/{unit_id}/archive/import",
        files={"file": ("x.zip", b"not a zip", "application/zip")},
        headers=_auth(token),
    )
    assert bad.status_code in (400, 422)


@pytest.mark.asyncio
async def test_archive_import_disabled_returns_404(client, monkeypatch):
    """With DM_ARCHIVE_IMPORT_ENABLED off (the launch default), the import endpoints don't
    exist for a client (404), and UsageOut advertises the capability so the clients hide the
    "Import an archive" UI. Export/download is unaffected — only importing is gated."""
    from app.config import get_settings

    token, unit_id, _ = await _ctx(client, "arc-import-gate@example.com")

    # On (the test default): usage advertises the capability.
    usage = (await client.get(f"/families/{unit_id}/usage", headers=_auth(token))).json()
    assert usage["archive_import_enabled"] is True

    # Turn it off on the cached settings instance the endpoints read.
    monkeypatch.setattr(get_settings(), "archive_import_enabled", False)

    usage = (await client.get(f"/families/{unit_id}/usage", headers=_auth(token))).json()
    assert usage["archive_import_enabled"] is False

    file = {"file": ("a.zip", b"PK\x03\x04", "application/zip")}
    for path in (f"/families/{unit_id}/archive/import", f"/families/{unit_id}/exports/import"):
        r = await client.post(path, files=file, headers=_auth(token))
        assert r.status_code == 404, (path, r.text)

    # Export/download stays available — only importing is hidden.
    assert (
        await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).status_code == 200


@pytest.mark.asyncio
async def test_archive_import_operator_flag_composes_with_the_env_gate(client, monkeypatch):
    """``DM_ARCHIVE_IMPORT_ENABLED`` stays the instance master switch; the ``archive_import``
    operator flag ANDs with it, so the feature can be switched off — or rolled out to named
    users — live from the admin console. ``UsageOut.archive_import_enabled`` carries the
    composed value, which is what every client gates its import UI on."""
    import app.db as _appdb
    from app.config import get_settings
    from app.models.feature_flag import FeatureFlag

    token, unit_id, _ = await _ctx(client, "arc-flag@example.com")
    h = _auth(token)
    user_id = (await client.get("/me", headers=h)).json()["id"]
    file = {"file": ("a.zip", b"PK\x03\x04", "application/zip")}
    sync_path = f"/families/{unit_id}/archive/import"
    async_path = f"/families/{unit_id}/exports/import"

    async def _usage() -> bool:
        return (await client.get(f"/families/{unit_id}/usage", headers=h)).json()[
            "archive_import_enabled"
        ]

    # Flag off for everyone → both import endpoints look absent, and usage says so.
    async with _appdb.SessionLocal() as session:
        session.add(
            FeatureFlag(
                key="archive_import",
                description="off for everyone",
                default_enabled=False,
                rules={},
            )
        )
        await session.commit()

    assert await _usage() is False
    for path in (sync_path, async_path):
        assert (await client.post(path, files=file, headers=h)).status_code == 404, path

    # Allowlisted to this user → reachable again. (The bogus zip is then rejected on its
    # merits — 422 "not a valid archive" from both paths, which means "past the gate".)
    async with _appdb.SessionLocal() as session:
        flag = (
            await session.execute(select(FeatureFlag).where(FeatureFlag.key == "archive_import"))
        ).scalar_one()
        flag.rules = {"allow": {"users": [user_id]}}
        await session.commit()

    assert await _usage() is True
    for path in (sync_path, async_path):
        assert (await client.post(path, files=file, headers=h)).status_code == 422, path

    # The env var is the master switch: no flag can turn the feature on for an instance
    # whose operator hasn't opted in.
    monkeypatch.setattr(get_settings(), "archive_import_enabled", False)
    assert await _usage() is False
    for path in (sync_path, async_path):
        assert (await client.post(path, files=file, headers=h)).status_code == 404, path


# --- Quota + duplicate guards on import ------------------------------------------------


async def _set_quota(unit_id: str, *, seats=..., storage=...) -> None:
    import app.db as _appdb
    from app.models.family import Family

    async with _appdb.SessionLocal() as session:
        family = await session.get(Family, uuid.UUID(unit_id))
        if seats is not ...:
            family.member_seats = seats
        if storage is not ...:
            family.storage_quota_bytes = storage
        await session.commit()


async def _quota_archive(client, email: str) -> bytes:
    """An archive declaring two people and one raw document — enough to trip either quota."""
    token, unit_id, self_id = await _ctx(client, email)
    h = _auth(token)
    await client.post(f"/families/{unit_id}/members", json={"display_name": "Mum"}, headers=h)
    await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": self_id, "document_type": "sleep_study"},
        files={"file": ("study.pdf", DOC, "application/pdf")},
        headers=h,
    )
    return (
        await client.get(
            f"/families/{unit_id}/archive", headers=await proof_headers(client, h, unit_id)
        )
    ).content


@pytest.mark.asyncio
async def test_import_is_refused_before_anything_lands_when_seats_are_short(client):
    """The seat check reads the archive's declared member count and fails BEFORE the first
    row — a half-imported family (people in, records denied) would be far worse than a 409."""
    archive = await _quota_archive(client, "seatq-src@example.com")

    token2, unit2, _ = await _ctx(client, "seatq-dst@example.com")
    h2 = _auth(token2)
    await _set_quota(unit2, seats=1)  # the destination already holds its own "self" person

    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h2,
    )
    assert imp.status_code == 409, imp.text  # typed capacity, not authority
    assert imp.json()["detail"]["code"] == "member_limit_reached"
    # Nothing was imported: only the destination's own person is there.
    members = (await client.get(f"/families/{unit2}/members", headers=h2)).json()
    assert len(members) == 1 and members[0]["display_name"] != "Mum"

    # Room for both → the same archive imports.
    await _set_quota(unit2, seats=3)
    ok = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h2,
    )
    assert ok.status_code == 200, ok.text
    assert len((await client.get(f"/families/{unit2}/members", headers=h2)).json()) == 3


@pytest.mark.asyncio
async def test_sync_import_refuses_on_declared_seats_before_any_apply(client, monkeypatch):
    """The sync import keeps the early declared-size check, so an archive
    that obviously cannot fit is refused before any apply work (the post-write admission in
    apply_portable_import still decides what does land)."""
    import app.api.data as data_api

    archive = await _quota_archive(client, "seatq-early-src@example.com")
    token2, unit2, _ = await _ctx(client, "seatq-early-dst@example.com")
    await _set_quota(unit2, seats=1)

    async def never(*_args, **_kwargs):
        raise AssertionError("apply_portable_import ran for an archive that cannot fit")

    monkeypatch.setattr(data_api, "apply_portable_import", never)
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=_auth(token2),
    )
    assert imp.status_code == 409, imp.text
    assert imp.json()["detail"]["code"] == "member_limit_reached"


@pytest.mark.asyncio
async def test_import_is_refused_before_anything_lands_when_storage_is_short(client):
    """Same, for bytes: the archive's declared document/photo sizes are weighed against the
    unit's storage quota up front (413), so no document is stored."""
    archive = await _quota_archive(client, "storeq-src@example.com")

    token2, unit2, _ = await _ctx(client, "storeq-dst@example.com")
    h2 = _auth(token2)
    await _set_quota(unit2, storage=8)  # smaller than the document the archive carries

    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h2,
    )
    assert imp.status_code == 413, imp.text
    assert (await client.get(f"/families/{unit2}/documents", headers=h2)).json() == []
    usage = (await client.get(f"/families/{unit2}/usage", headers=h2)).json()
    assert usage["storage_used_bytes"] == 0


@pytest.mark.asyncio
async def test_async_import_is_refused_at_request_time_without_creating_a_job(client):
    """The async path checks the same quotas at request time, so the user gets the error on
    the upload instead of a failed job they have to go and read."""
    archive = await _quota_archive(client, "asyncq-src@example.com")

    token2, unit2, _ = await _ctx(client, "asyncq-dst@example.com")
    h2 = _auth(token2)
    await _set_quota(unit2, seats=1)
    seats = await client.post(
        f"/families/{unit2}/exports/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h2,
    )
    assert seats.status_code == 409, seats.text
    assert seats.json()["detail"]["code"] == "member_limit_reached"

    await _set_quota(unit2, seats=None, storage=8)
    storage = await client.post(
        f"/families/{unit2}/exports/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h2,
    )
    assert storage.status_code == 413, storage.text
    assert (await client.get(f"/families/{unit2}/exports", headers=h2)).json() == []


@pytest.mark.asyncio
async def test_importing_the_same_archive_twice_is_refused_unless_forced(client):
    """Import is additive and id-remapping, so a double import silently duplicates a whole
    family. The fingerprint guard turns that into a 409 the client can offer to override."""
    token, unit_id, self_id = await _ctx(client, "dupe-src@example.com")
    await _seed(client, token, unit_id, self_id)
    archive = (
        await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).content

    token2, unit2, _ = await _ctx(client, "dupe-dst@example.com")
    h2 = _auth(token2)
    files = {"file": ("archive.zip", archive, "application/zip")}
    first = await client.post(f"/families/{unit2}/archive/import", files=files, headers=h2)
    assert first.status_code == 200, first.text
    imported_members = len((await client.get(f"/families/{unit2}/members", headers=h2)).json())

    again = await client.post(f"/families/{unit2}/archive/import", files=files, headers=h2)
    assert again.status_code == 409, again.text
    assert again.json()["detail"].startswith("archive_already_imported")
    # The refusal changed nothing.
    assert len((await client.get(f"/families/{unit2}/members", headers=h2)).json()) == (
        imported_members
    )

    forced = await client.post(
        f"/families/{unit2}/archive/import", files=files, params={"force": "true"}, headers=h2
    )
    assert forced.status_code == 200, forced.text


@pytest.mark.asyncio
async def test_duplicate_guard_sees_through_the_passphrase_container(client):
    """The passphrase container is nonced, so wrapping one archive twice yields two different
    files. The fingerprint is taken over the UNWRAPPED zip, so both are the same import."""
    import app.export.archive_crypto as archive_crypto

    token, unit_id, self_id = await _ctx(client, "dupe-enc-src@example.com")
    await _seed(client, token, unit_id, self_id)
    archive = (
        await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).content

    wrapped = io.BytesIO()
    archive_crypto.wrap_stream(io.BytesIO(archive), wrapped, "correct-horse-battery-staple")

    token2, unit2, _ = await _ctx(client, "dupe-enc-dst@example.com")
    h2 = _auth(token2)
    plain = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h2,
    )
    assert plain.status_code == 200, plain.text

    again = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip.enc", wrapped.getvalue(), "application/octet-stream")},
        headers={**h2, "X-Archive-Passphrase": "correct-horse-battery-staple"},
    )
    assert again.status_code == 409, again.text
    assert again.json()["detail"].startswith("archive_already_imported")


@pytest.mark.asyncio
async def test_async_import_records_the_fingerprint_and_refuses_a_repeat(client):
    """The worker records the import against the fingerprint stamped on the job at request
    time; the next upload of the same archive is refused before a second job is created."""
    import app.db as _appdb
    from app.models.archive_import import ArchiveImportRecord

    token, unit_id, self_id = await _ctx(client, "dupe-async-src@example.com")
    await _seed(client, token, unit_id, self_id)
    archive = (
        await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).content

    token2, unit2, _ = await _ctx(client, "dupe-async-dst@example.com")
    h2 = _auth(token2)
    files = {"file": ("archive.zip", archive, "application/zip")}
    job = await client.post(f"/families/{unit2}/exports/import", files=files, headers=h2)
    assert job.status_code == 202, job.text
    assert job.json()["status"] == "ready"  # the inline dispatcher ran the worker flow

    async with _appdb.SessionLocal() as session:
        rows = list(
            (
                await session.execute(
                    select(ArchiveImportRecord).where(
                        ArchiveImportRecord.family_id == uuid.UUID(unit2)
                    )
                )
            ).scalars()
        )
    assert len(rows) == 1 and len(rows[0].fingerprint) == 64

    again = await client.post(f"/families/{unit2}/exports/import", files=files, headers=h2)
    assert again.status_code == 409, again.text
    assert again.json()["detail"].startswith("archive_already_imported")
    assert len((await client.get(f"/families/{unit2}/exports", headers=h2)).json()) == 1


@pytest.mark.asyncio
async def test_supplement_span_history_round_trips(client):
    """A stop-then-restart must survive export+import as TWO periods.

    `Supplement.ended_on` is cleared on reactivation, so without the nested `spans` the
    archive would flatten a Jan-Mar / Aug-now history into one unbroken band from January —
    overstating exposure exactly where a chart overlay is read.
    """
    token, unit_id, self_id = await _ctx(client, "span-src@example.com")
    h = _auth(token)
    sid = (
        await client.post(
            f"/families/{unit_id}/supplements",
            json={
                "member_id": self_id,
                "kind": "medication",
                "name": "Sertraline",
                "frequency": "daily",
                "started_on": "2026-01-10",
            },
            headers=h,
        )
    ).json()["id"]
    await client.patch(
        f"/families/{unit_id}/supplements/{sid}",
        json={"active": False, "ended_on": "2026-03-15"},
        headers=h,
    )
    await client.patch(f"/families/{unit_id}/supplements/{sid}", json={"active": True}, headers=h)

    archive = (
        await client.get(
            f"/families/{unit_id}/archive", headers=await proof_headers(client, h, unit_id)
        )
    ).content

    token2, unit2, _ = await _ctx(client, "span-dst@example.com")
    h2 = _auth(token2)
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h2,
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["counts"]["supplement_spans"] == 2

    supps = (
        await client.get(
            f"/families/{unit2}/supplements",
            params={"include_inactive": "true"},
            headers=h2,
        )
    ).json()
    restarted = next(s for s in supps if s["name"] == "Sertraline")
    spans = restarted["spans"]
    assert len(spans) == 2
    assert spans[0]["started_on"] == "2026-01-10"
    assert spans[0]["ended_on"] == "2026-03-15"
    assert spans[1]["ended_on"] is None


async def _import_into_new_unit(client, archive: bytes, email: str) -> tuple[dict, str]:
    """Import ``archive`` into a fresh unit. Returns (auth headers, unit id)."""
    token, unit, _ = await _ctx(client, email)
    h = _auth(token)
    imp = await client.post(
        f"/families/{unit}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h,
    )
    assert imp.status_code == 200, imp.text
    return h, unit


async def _regimen_by_name(client, h: dict, unit: str) -> dict[str, dict]:
    rows = (
        await client.get(
            f"/families/{unit}/supplements", params={"include_inactive": "true"}, headers=h
        )
    ).json()
    return {s["name"]: s for s in rows}


@pytest.mark.asyncio
async def test_imported_unknown_regimen_kind_remains_searchable(client):
    """Legacy/custom kinds round-trip unchanged and have no known search subtype."""
    token, family, member = await _ctx(client, "custom-kind-src@example.com")
    response = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={
            "member_id": member,
            "kind": "custom",
            "name": "Imported search fixture",
            "frequency": "daily",
            "exclude_from_processing": False,
        },
    )
    assert response.status_code == 201, response.text
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as exported:
        [stored] = json.loads(exported.read("data/supplements.json"))
    assert stored["kind"] == "custom"

    auth, target = await _import_into_new_unit(
        client, archive.content, "custom-kind-dst@example.com"
    )
    item = (await _regimen_by_name(client, auth, target))["Imported search fixture"]
    assert item["kind"] == "custom"
    assert item["id"] != response.json()["id"]
    assert item["member_id"] != member
    # Both the cold imported corpus and its warm cache must serialize successfully.
    for _ in range(2):
        result = await client.get(
            f"/families/{target}/search", params={"q": "Imported search fixture"}, headers=auth
        )
        assert result.status_code == 200, result.text
        [hit] = result.json()["hits"]
        assert hit["kind"] == "supplement"
        assert hit["regimen_kind"] is None
        assert hit["id"] == item["id"]
        assert hit["member_id"] == item["member_id"]
        assert hit["title"] == "Imported search fixture"
        assert result.json()["truncated"] is False


async def _stored_schedule(supplement_id: str) -> dict | None:
    """The row's ``schedule`` column as stored — the API's is the EFFECTIVE schedule, which
    a row with no stored schedule would still report (derived from its frequency)."""
    import app.db as _appdb
    from app.models.supplement import Supplement

    async with _appdb.SessionLocal() as session:
        row = await session.get(Supplement, uuid.UUID(supplement_id))
        assert row is not None
        return row.schedule


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("kind", ["medication", "supplement"])
async def test_supplement_schedule_round_trips_and_rearms_reminders(client, private, kind):
    """The dose schedule is the regimen's source of truth, so the archive carries it verbatim
    and the import restores it with its derived ``frequency`` — and, when it asks for
    reminders, re-creates them (the archive never carries reminder events: a cycle's are one
    per on-day per timed slot, in the schedule's timezone). A stopped item keeps its schedule
    but must not start nudging again."""
    import app.db as _appdb
    from app.export.portable import build_portable_archive
    from app.models.schedule import CalendarEvent
    from app.models.supplement import SupplementIntake
    from app.security.principal import Principal
    from app.security.rotation import _is_private_slot

    token, unit_id, self_id = await _ctx(client, "sched-src@example.com")
    h = _auth(token)
    name = "Hidden private name" if private else "Letrozole"
    cycle = {
        "pattern": "cycle",
        "cycle_on": 3,
        "cycle_off": 4,
        "anchor_date": "2026-09-07",
        "slots": [{"time": "20:00", "label": None}, {"time": "08:00", "label": "with_breakfast"}],
        "remind": True,
        "tz": "Europe/London",
    }
    made = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": self_id,
            "kind": kind,
            "name": name,
            "schedule": cycle,
            "dose": 7.5,
            "dose_unit": "mg",
            "notes": "Hidden private reason",
            "started_on": "2026-09-07",
            "exclude_from_processing": private,
        },
        headers=h,
    )
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    logged = await client.post(
        f"/families/{unit_id}/supplements/{sid}/log",
        headers=h,
        json={"taken_on": "2026-09-07", "taken_at": "2026-09-07T07:00:00Z", "dose": "2.5 mg"},
    )
    assert logged.status_code == 201, logged.text
    stopped = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": self_id,
            "name": "Iron",
            "schedule": {
                "pattern": "daily",
                "slots": [{"time": "09:00", "label": None}],
                "remind": True,
                "tz": "Europe/London",
            },
        },
        headers=h,
    )
    assert stopped.status_code == 201, stopped.text
    paused = await client.patch(
        f"/families/{unit_id}/supplements/{stopped.json()['id']}",
        json={"active": False},
        headers=h,
    )
    assert paused.status_code == 200, paused.text
    stored = await _stored_schedule(sid)
    assert stored is not None

    user_id = (await client.get("/me", headers=h)).json()["id"]
    async with _appdb.SessionLocal() as session:
        spool, _ = await build_portable_archive(
            session,
            uuid.UUID(unit_id),
            Principal.user(user_id),
            now=datetime.datetime(2026, 9, 7, 12, tzinfo=datetime.UTC),
        )
        archive = spool.read()
        spool.close()
    rows = json.loads(zipfile.ZipFile(io.BytesIO(archive)).read("data/supplements.json"))
    exported = next(s for s in rows if s["id"] == sid)
    assert exported["name"] == name
    assert exported["kind"] == kind
    assert exported["exclude_from_processing"] is private
    assert exported["dose"] == 7.5 and exported["dose_unit"] == "mg"
    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        intakes = json.loads(zipped.read("data/supplement_intakes.json"))
        assert [(i["id"], i["supplement_id"], i["taken_on"], i["dose"]) for i in intakes] == [
            (logged.json()["id"], sid, "2026-09-07", "2.5 mg")
        ]
        # Which reminder a dose answered is internal: an import re-creates its reminders.
        assert all("reminder_event_id" not in i and "reminder_on" not in i for i in intakes)
        assert all(
            e.get("supplement_id") is None for e in json.loads(zipped.read("data/events.json"))
        )
    assert exported["schedule"] == stored
    assert exported["frequency"] == "custom"

    h2, unit2 = await _import_into_new_unit(client, archive, "sched-dst@example.com")
    regimen = await _regimen_by_name(client, h2, unit2)
    letrozole = regimen[name]
    assert letrozole["id"] != sid
    assert letrozole["kind"] == kind
    assert letrozole["exclude_from_processing"] is private
    assert letrozole["dose"] == 7.5 and letrozole["notes"] == "Hidden private reason"
    assert [(s["started_on"], s["ended_on"]) for s in letrozole["spans"]] == [
        (s["started_on"], s["ended_on"]) for s in made.json()["spans"]
    ]
    assert letrozole["schedule"] == stored
    assert await _stored_schedule(letrozole["id"]) == stored
    assert letrozole["frequency"] == "custom"
    assert letrozole["reminder_times"] == ["08:00", "20:00"]
    async with _appdb.SessionLocal() as session:
        events = list(
            (
                await session.execute(
                    select(CalendarEvent).where(
                        CalendarEvent.supplement_id == uuid.UUID(letrozole["id"])
                    )
                )
            ).scalars()
        )
        intake = (
            await session.scalars(
                select(SupplementIntake).where(
                    SupplementIntake.supplement_id == uuid.UUID(letrozole["id"])
                )
            )
        ).one()
        assert str(intake.id) != logged.json()["id"]
        assert str(intake.member_id) == letrozole["member_id"]
        assert intake.taken_on == datetime.date(2026, 9, 7)
        # The recorded dose is re-encrypted under the new intake, in its regimen's slot.
        assert intake.dose_ciphertext is not None
        assert _is_private_slot(intake.dose_ciphertext) is private
    listed = await client.get(
        f"/families/{unit2}/supplement-intakes",
        params={"supplement_id": letrozole["id"]},
        headers=h2,
    )
    assert listed.status_code == 200, listed.text
    assert [i["dose"] for i in listed.json()] == ["2.5 mg"]
    live_events = await client.get(f"/families/{unit2}/events", headers=h2)
    assert live_events.status_code == 200, live_events.text
    titles = {e["title"] for e in live_events.json() if e["supplement_id"] == letrozole["id"]}
    assert titles == {f"{kind.title()} reminder" if private else f"Take {name}"}
    assert len(events) == 3 * 2  # one event per on-day, per timed slot
    assert {e.timezone for e in events} == {"Europe/London"}
    assert {e.recurrence_interval for e in events} == {7}

    iron = regimen["Iron"]
    assert iron["active"] is False
    assert iron["schedule"]["remind"] is True
    # A paused item reports the times reactivating re-arms, but none is armed yet.
    assert iron["reminder_times"] == ["09:00"]
    async with _appdb.SessionLocal() as session:
        armed = await session.execute(
            select(CalendarEvent.id).where(CalendarEvent.supplement_id == uuid.UUID(iron["id"]))
        )
        assert armed.first() is None


@pytest.mark.asyncio
async def test_stored_timing_conflict_round_trips_unrepaired(client):
    """A schedule stored with 'At night' at 08:00 (an older editor's leftover) is
    archived and imported exactly — pair, zone and reminders — never fixed on import."""
    import app.db as _appdb
    from app.export.portable import build_portable_archive
    from app.models.schedule import CalendarEvent
    from app.models.supplement import Supplement
    from app.security.principal import Principal

    token, unit_id, self_id = await _ctx(client, "timing-src@example.com")
    h = _auth(token)
    made = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": self_id,
            "kind": "medication",
            "name": "Timing fixture",
            "started_on": "2026-09-07",
            "schedule": {
                "pattern": "daily",
                "slots": [{"time": "21:00", "label": "night"}],
                "remind": True,
                "tz": "Europe/London",
            },
        },
        headers=h,
    )
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    async with _appdb.SessionLocal() as session:
        row = await session.get(Supplement, uuid.UUID(sid))
        assert row is not None
        row.schedule = {**row.schedule, "slots": [{"time": "08:00", "label": "night"}]}
        await session.commit()
    stored = await _stored_schedule(sid)
    assert stored is not None and stored["slots"] == [{"time": "08:00", "label": "night"}]

    user_id = (await client.get("/me", headers=h)).json()["id"]
    async with _appdb.SessionLocal() as session:
        spool, _ = await build_portable_archive(
            session,
            uuid.UUID(unit_id),
            Principal.user(user_id),
            now=datetime.datetime(2026, 9, 7, 12, tzinfo=datetime.UTC),
        )
        archive = spool.read()
        spool.close()
    rows = json.loads(zipfile.ZipFile(io.BytesIO(archive)).read("data/supplements.json"))
    assert next(s for s in rows if s["id"] == sid)["schedule"] == stored

    h2, unit2 = await _import_into_new_unit(client, archive, "timing-dst@example.com")
    imported = (await _regimen_by_name(client, h2, unit2))["Timing fixture"]
    assert imported["schedule"] == stored
    assert await _stored_schedule(imported["id"]) == stored
    assert imported["reminder_times"] == ["08:00"]
    async with _appdb.SessionLocal() as session:
        events = list(
            (
                await session.execute(
                    select(CalendarEvent).where(
                        CalendarEvent.supplement_id == uuid.UUID(imported["id"])
                    )
                )
            ).scalars()
        )
    assert [(e.scheduled_time, e.timezone) for e in events] == [("08:00", "Europe/London")]


@pytest.mark.asyncio
async def test_archive_without_schedules_imports_the_legacy_schedule(client):
    """An archive written before schedules carries only ``frequency``: the import stores the
    schedule that frequency means (``legacy_schedule`` — a weekly item on its start date's
    weekday), so the row is never left without one, and nothing starts reminding."""
    from app.services.dose_schedule import legacy_schedule

    token, unit_id, self_id = await _ctx(client, "legacy-sched-src@example.com")
    h = _auth(token)
    legacy = (("Metformin", "twice_daily"), ("Methotrexate", "weekly"))
    for name, frequency in legacy:
        made = await client.post(
            f"/families/{unit_id}/supplements",
            json={
                "member_id": self_id,
                "kind": "medication",
                "name": name,
                "frequency": frequency,
                "started_on": "2026-07-01",
            },
            headers=h,
        )
        assert made.status_code == 201, made.text
    archive = (
        await client.get(
            f"/families/{unit_id}/archive", headers=await proof_headers(client, h, unit_id)
        )
    ).content

    # Rewrite the archive as one written before the field existed.
    src = zipfile.ZipFile(io.BytesIO(archive))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "data/supplements.json":
                rows = json.loads(data)
                assert all(r.pop("schedule") for r in rows)
                data = json.dumps(rows).encode()
            out.writestr(info.filename, data)

    h2, unit2 = await _import_into_new_unit(client, buf.getvalue(), "legacy-sched-dst@example.com")
    regimen = await _regimen_by_name(client, h2, unit2)
    start = datetime.date(2026, 7, 1)  # a Wednesday
    for name, frequency in legacy:
        row = regimen[name]
        expected = legacy_schedule(frequency, start).model_dump(mode="json")
        assert row["frequency"] == frequency
        assert row["schedule"] == expected
        assert await _stored_schedule(row["id"]) == expected
        assert row["reminder_times"] == []
    assert regimen["Methotrexate"]["schedule"]["weekdays"] == [2]


@pytest.mark.asyncio
async def test_row_without_a_stored_schedule_exports_what_the_live_app_shows(client):
    """A row whose ``schedule`` column is NULL (restored from a pre-0156 backup) exports the
    schedule the live app derives for it — its reminder clock times, and a weekly item's
    weekday from its reminder event — not a bare frequency with untimed slots. Otherwise the
    archive, its viewer text and a re-import all lose the reminders the live app shows."""
    import app.db as _appdb
    from app.models.supplement import Supplement

    token, unit_id, self_id = await _ctx(client, "null-sched-src@example.com")
    h = _auth(token)
    items = (
        ("Metformin", "twice_daily", ["08:00", "20:00"]),
        ("Methotrexate", "weekly", ["09:00"]),
    )
    for name, frequency, times in items:
        made = await client.post(
            f"/families/{unit_id}/supplements",
            json={
                "member_id": self_id,
                "kind": "medication",
                "name": name,
                "frequency": frequency,
                "reminder_times": times,
                "started_on": "2026-07-01",  # a Wednesday: the weekly reminder fires on Wed
            },
            headers=h,
        )
        assert made.status_code == 201, made.text
    # Make them pre-0156 rows. The weekly item's start moves to a Friday, so only its
    # reminder event still says Wednesday (as a pre-schedule row's could).
    async with _appdb.SessionLocal() as session:
        rows = (
            await session.execute(
                select(Supplement).where(Supplement.family_id == uuid.UUID(unit_id))
            )
        ).scalars()
        for row in rows:
            row.schedule = None
            if row.frequency == "weekly":
                row.started_on = datetime.date(2026, 7, 3)
        await session.commit()
    live = await _regimen_by_name(client, h, unit_id)
    assert live["Methotrexate"]["schedule"]["weekdays"] == [2]
    assert live["Metformin"]["schedule"]["remind"] is True

    archive = (
        await client.get(
            f"/families/{unit_id}/archive", headers=await proof_headers(client, h, unit_id)
        )
    ).content
    exported = {
        r["name"]: r["schedule"]
        for r in json.loads(zipfile.ZipFile(io.BytesIO(archive)).read("data/supplements.json"))
    }
    for name, _, _ in items:
        assert exported[name] == live[name]["schedule"], name

    h2, unit2 = await _import_into_new_unit(client, archive, "null-sched-dst@example.com")
    regimen = await _regimen_by_name(client, h2, unit2)
    for name, _, times in items:
        assert regimen[name]["schedule"] == live[name]["schedule"], name
        assert regimen[name]["reminder_times"] == times, name


@pytest.mark.asyncio
async def test_historical_import_recomputes_supplied_canonical_and_preserves_originals(client):
    import copy

    from cryptography.exceptions import InvalidTag

    from app import db
    from app.audit.log import AUDIT_FIXED_REASON
    from app.models.audit import AuditAction, AuditLog
    from app.models.measurement import Measurement
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    token, family, member = await _ctx(client, "canonical-archive-src@example.com")
    created = await client.post(
        f"/families/{family}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "blood_glucose",
            "value": 90.091,
            "unit": "mg/dL",
            "notes": "archive original",
        },
    )
    assert created.status_code == 201, created.text
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        entries = {name: z.read(name) for name in z.namelist()}
    original = json.loads(entries["data/measurements.json"])[0]
    supplied = copy.deepcopy(original)
    supplied.update(
        canonical_value=500, canonical_unit="mmol/L", canonical_status="ready", canonical_version=1
    )
    historical = copy.deepcopy(original)
    historical.update(id=str(uuid.uuid4()), metric_type="weight", value=2000, unit="cups")
    custom = copy.deepcopy(original)
    custom.update(
        id=str(uuid.uuid4()), metric_type="other", custom_metric="Scoops", value=2, unit="cups"
    )
    # These two are legacy rows without supplied derived fields; only `supplied`
    # above intentionally forges a canonical lane. Schema-4 exports now carry it.
    for legacy in (historical, custom):
        for key in tuple(legacy):
            if key.startswith("canonical_"):
                del legacy[key]
    inputs = [supplied, historical, custom]
    entries["data/measurements.json"] = json.dumps(inputs).encode()
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    token2, family2, _ = await _ctx(client, "canonical-archive-dst@example.com")
    imported = await client.post(
        f"/families/{family2}/archive/import",
        headers=_auth(token2),
        files={"file": ("archive.zip", blob.getvalue(), "application/zip")},
    )
    assert imported.status_code == 200, imported.text
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(Measurement).where(Measurement.family_id == uuid.UUID(family2))
            )
        )
        assert len(rows) == 3 and all(str(r.id) not in {i["id"] for i in inputs} for r in rows)
        async with open_family_cipher(
            session, uuid.UUID(family2), Principal.worker("test"), reason="canonical archive test"
        ) as cipher:
            by_status = {decrypt_measurement(cipher, r).canonical_status: r for r in rows}
            assert set(by_status) == {"ready", "unconvertible", "custom"}
            row = by_status["ready"]
            assert derived_pair(cipher, row) == {"value": 5, "value2": None}
            with pytest.raises(InvalidTag):
                cipher.decrypt(
                    row.value_ciphertext,
                    context=field_aad("measurement", original["id"], "value_ciphertext"),
                )
        audits = list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.family_id == uuid.UUID(family2),
                    AuditLog.action == AuditAction.data_import,
                )
            )
        )
        # An ordinary audit reason is the fixed template; the mismatch count is not kept.
        assert [a.reason for a in audits] == [AUDIT_FIXED_REASON]
    exported = await client.get(
        f"/families/{family2}/archive", headers=await proof_headers(client, _auth(token2), family2)
    )
    with zipfile.ZipFile(io.BytesIO(exported.content)) as z:
        assert json.loads(z.read("manifest.json"))["schema_version"] == 6
        outputs = json.loads(z.read("data/measurements.json"))
    keys = ("metric_type", "value", "value2", "unit", "notes", "measured_at")
    assert sorted([tuple(str(v[k]) for k in keys) for v in outputs]) == sorted(
        [tuple(str(v[k]) for k in keys) for v in inputs]
    )


@pytest.mark.asyncio
async def test_row_and_chunk_unit_provenance_survives_archive_import_and_reexport(client):
    from app import db
    from app.models.measurement import Measurement, MeasurementChunk, MetricType, ObservationSource
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.measurement import write_measurement_value
    from app.services.measurement_codec import ChunkSample

    token, family, member = await _ctx(client, "archive-unit-provenance@example.com")
    response = await client.post(
        f"/families/{family}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "weight",
            "value": 100,
            "unit": " lbs ",
        },
    )
    assert response.status_code == 201, response.text
    at = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        chunk = MeasurementChunk(
            id=uuid.uuid4(),
            family_id=uuid.UUID(family),
            member_id=uuid.UUID(member),
            metric_type=MetricType.weight,
            unit="lb",
            original_unit="pounds",
            source=ObservationSource.device,
            day=at.date(),
            start_at=at,
            end_at=at,
            count=1,
            payload_ciphertext=b"",
        )
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.worker("test"), reason="archive unit"
        ) as cipher:
            write_measurement_value(
                cipher, chunk, samples=[ChunkSample(at, 101, None)], mode="ingest"
            )
        session.add(chunk)
        await session.commit()
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        entries = json.loads(z.read("data/measurements.json"))
    assert sorted((r["value"], r["unit"], r["original_unit"]) for r in entries) == [
        (100, "lb", "lbs"),
        (101, "lb", "pounds"),
    ]
    auth, target = await _import_into_new_unit(
        client, archive.content, "archive-unit-provenance-dst@example.com"
    )
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(Measurement).where(Measurement.family_id == uuid.UUID(target))
            )
        )
        assert sorted((r.unit, r.original_unit) for r in rows) == [("lb", "lbs"), ("lb", "pounds")]
    exported = await client.get(
        f"/families/{target}/archive", headers=await proof_headers(client, auth, target)
    )
    with zipfile.ZipFile(io.BytesIO(exported.content)) as z:
        rows = json.loads(z.read("data/measurements.json"))
    assert sorted((r["value"], r["unit"], r["original_unit"]) for r in rows) == [
        (100, "lb", "lbs"),
        (101, "lb", "pounds"),
    ]


@pytest.mark.parametrize("change", [{"value": 2**70}, {"notes": "x\ud800y"}])
async def test_a_reading_that_could_not_be_exported_again_is_refused(client, change):
    token, family, member = await _ctx(client, "archive-odd-reading@example.com")
    response = await client.post(
        f"/families/{family}/measurements",
        headers=_auth(token),
        json={"member_id": member, "metric_type": "weight", "value": 70, "unit": "kg"},
    )
    assert response.status_code == 201, response.text
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    blob = _rewrite_dataset(archive.content, "measurements", lambda rows: [rows[0] | change])
    refused = await _import_file(client, token, family, blob)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == (
        "data/measurements.json, row 1 has a value that cannot be stored"
    )


async def _assert_archive_provenance_is_only_a_unit(client):
    from app import db
    from app.models.measurement import Measurement
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.measurement import decrypt_measurement

    suffix = uuid.uuid4().hex
    token, family, member = await _ctx(client, f"archive-provenance-{suffix}@example.com")
    response = await client.post(
        f"/families/{family}/measurements",
        headers=_auth(token),
        json={"member_id": member, "metric_type": "weight", "value": 100, "unit": "lb"},
    )
    assert response.status_code == 201, response.text
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    rewritten = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(archive.content)) as src,
        zipfile.ZipFile(rewritten, "w") as dst,
    ):
        original = json.loads(src.read("data/measurements.json"))[0]
        rows = []
        for i, provenance in enumerate(
            ("clinical prose describing symptoms", "x" * 257, " pounds ")
        ):
            rows.append(
                {**original, "id": str(uuid.uuid4()), "value": 100 + i, "original_unit": provenance}
            )
        for name in src.namelist():
            dst.writestr(
                name,
                json.dumps(rows).encode() if name == "data/measurements.json" else src.read(name),
            )
    _, target = await _import_into_new_unit(
        client, rewritten.getvalue(), f"archive-provenance-dst-{suffix}@example.com"
    )
    async with db.SessionLocal() as session:
        saved = list(
            await session.scalars(
                select(Measurement)
                .where(Measurement.family_id == uuid.UUID(target))
                .order_by(Measurement.created_at, Measurement.id)
            )
        )
        assert len(saved) == 3
        assert sorted((r.unit, r.original_unit) for r in saved if r.original_unit) == [
            ("lb", "pounds")
        ]
        assert sum(r.original_unit is None for r in saved) == 2
        async with open_family_cipher(
            session, uuid.UUID(target), Principal.worker("test"), reason="archive provenance"
        ) as cipher:
            assert sorted(
                (decrypt_measurement(cipher, r).value, r.original_unit) for r in saved
            ) == [
                (100, None),
                (101, None),
                (102, "pounds"),
            ]


@pytest.mark.asyncio
async def test_archive_drops_prose_and_overlong_provenance_keeps_readings(client):
    await _assert_archive_provenance_is_only_a_unit(client)


@pytest.mark.pg
@pytest.mark.asyncio
async def test_pg_archive_257_character_provenance_does_not_abort_import(pg_client):
    await _assert_archive_provenance_is_only_a_unit(pg_client)


def measurement_archive_entries():
    from pathlib import Path

    return json.loads((Path(__file__).parent / "fixtures/archive_measurements.json").read_text())


def zip_entries(entries):
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as archive:
        for name, value in entries.items():
            archive.writestr(name, json.dumps(value))
    return blob.getvalue()


async def fixed_measurement_archive(family):
    from app import db
    from app.export.portable import build_portable_archive
    from app.security.principal import Principal

    async with db.SessionLocal() as session:
        from app.services.feature_flags import PolicyActor

        spool, _ = await build_portable_archive(
            session,
            uuid.UUID(str(family)),
            Principal.worker("archive-test"),
            now=datetime.datetime(2026, 10, 16, 9, 1, tzinfo=datetime.UTC),
            export_actor=PolicyActor(None, export_mode="operator"),
        )
        try:
            return spool.read()
        finally:
            spool.close()
            await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("forged", [False, True])
async def test_measurement_archive_import_reexports_both_representations(client, caplog, forged):
    from tests.test_viewer_emit import shard_payload

    entries = measurement_archive_entries()
    if forged:
        entries["manifest.json"]["measurement_units"] = {"registry_version": 99}
        for row in entries["data/measurements.json"]:
            row.update(
                canonical_value=999,
                canonical_value2=999,
                canonical_unit="forged",
                canonical_status="ready",
                canonical_version=99,
            )
    originals = entries["data/measurements.json"]
    token, family, _ = await _ctx(client, "measurement-import@example.com")
    result = await client.post(
        f"/families/{family}/archive/import",
        headers=_auth(token),
        files={"file": ("archive.zip", zip_entries(entries), "application/zip")},
    )
    assert result.status_code == 200, result.text
    from app import db
    from app.audit.log import AUDIT_FIXED_REASON
    from app.models.audit import AuditAction, AuditLog

    async with db.SessionLocal() as session:
        reasons = list(
            await session.scalars(
                select(AuditLog.reason).where(
                    AuditLog.family_id == uuid.UUID(family),
                    AuditLog.action == AuditAction.data_import,
                )
            )
        )
        # As test_historical_import_recomputes_supplied_canonical_and_preserves_originals):
        # an ordinary import reason is the fixed template; the mismatch count is not kept.
        assert reasons == [AUDIT_FIXED_REASON]
    for round_trip in range(2):
        blob = await fixed_measurement_archive(family)
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["format"] == "dossiermd.archive.v2"
            assert manifest["schema_version"] == 6
            assert manifest["measurement_units"]["registry_version"] == 1
            boot = shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
            assert boot["boot_protocol"] == 1
            assert boot["measurement_units"] == manifest["measurement_units"]
            # The resolved policies ride as optional metadata, mirrored in boot.
            assert manifest["measurement_policy_version"] == boot["measurement_policy_version"] == 1
            assert boot["resolved_measurement_ranges"] == manifest["resolved_measurement_ranges"]
            assert "urgent_resources" not in manifest and "urgent_resources" not in boot
            # The public NIH/FNB reference rides every archive, mirrored in boot, and is
            # regenerated on each (re-)export rather than copied from an imported manifest.
            assert manifest["nutrient_reference"]["version"] == "nih-fnb-adult-ul-2026-10-16-v1"
            assert boot["nutrient_reference"] == manifest["nutrient_reference"]
            rows = sorted(
                json.loads(archive.read("data/measurements.json")), key=lambda r: r["measured_at"]
            )
            keys = ("metric_type", "custom_metric", "unit", "value", "value2", "notes")
            assert [[r.get(k) for k in keys] for r in rows] == [
                [r.get(k) for k in keys] for r in originals
            ]
            assert [
                datetime.datetime.fromisoformat(r["measured_at"]).replace(tzinfo=datetime.UTC)
                for r in rows
            ] == [
                datetime.datetime.fromisoformat(r["measured_at"]).astimezone(datetime.UTC)
                for r in originals
            ]
            assert [r["original_unit"] for r in rows] == [r.get("original_unit") for r in originals]
            assert (rows[0]["canonical_value"], rows[0]["canonical_unit"]) == (5, "mmol/L")
            assert rows[2]["canonical_value2"] == pytest.approx(75.0062)
            assert rows[3]["canonical_status"] == "custom"
            assert (
                rows[4]["canonical_status"] == "unconvertible"
                and rows[4]["canonical_value"] is None
            )
            assert rows[5]["canonical_value"] == 5  # blank known unit has its documented default
            assert all(r["canonical_version"] == 1 for r in rows)
            emitted = [
                r
                for item in boot["datasets"]
                if item["key"] == "measurements"
                for name in item["files"]
                for r in shard_payload(
                    archive.read("viewer/data/" + name).decode(),
                    "measurements",
                    int(name.rsplit("-", 1)[1].split(".")[0]),
                )["rows"]
            ]
            assert sorted(emitted, key=lambda r: r["measured_at"]) == [
                {**r, "source_id": None, "source_label": None} for r in rows
            ]
        if round_trip == 0:
            token, family, _ = await _ctx(client, "measurement-second@example.com")
            result = await client.post(
                f"/families/{family}/archive/import",
                headers=_auth(token),
                files={"file": ("current.zip", blob, "application/zip")},
            )
            assert result.status_code == 200, result.text
    assert "original glucose note" not in caplog.text and "forged" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("tamper", ["version", "scale"])
async def test_descriptor_only_tamper_is_counted_without_trusting_it(client, caplog, tamper):
    from app import db
    from app.audit.log import AUDIT_FIXED_REASON
    from app.models.audit import AuditAction, AuditLog

    token, source, _ = await _ctx(client, "descriptor-source@example.com")
    result = await client.post(
        f"/families/{source}/archive/import",
        headers=_auth(token),
        files={
            "file": ("archive.zip", zip_entries(measurement_archive_entries()), "application/zip")
        },
    )
    assert result.status_code == 200, result.text
    with zipfile.ZipFile(io.BytesIO(await fixed_measurement_archive(source))) as archive:
        entries = {
            name: json.loads(archive.read(name))
            for name in archive.namelist()
            if name == "manifest.json" or name.startswith("data/") and name.endswith(".json")
        }
    originals = entries["data/measurements.json"]
    descriptor = entries["manifest.json"]["measurement_units"]
    if tamper == "version":
        descriptor["registry_version"] = 99
    else:
        descriptor["metrics"]["blood_glucose"]["scale_offset"]["mg/dL"]["scale"] = 999
    token, target, _ = await _ctx(client, "descriptor-target@example.com")
    result = await client.post(
        f"/families/{target}/archive/import",
        headers=_auth(token),
        files={"file": ("descriptor.zip", zip_entries(entries), "application/zip")},
    )
    assert result.status_code == 200, result.text
    assert result.json()["counts"]["measurements"] == 6
    async with db.SessionLocal() as session:
        reasons = list(
            await session.scalars(
                select(AuditLog.reason).where(
                    AuditLog.family_id == uuid.UUID(target),
                    AuditLog.action == AuditAction.data_import,
                )
            )
        )
    # The audit row keeps the fixed reason: the mismatch count is not audited.
    assert reasons == [AUDIT_FIXED_REASON]
    with zipfile.ZipFile(io.BytesIO(await fixed_measurement_archive(target))) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["measurement_units"]["registry_version"] == 1
        assert manifest["measurement_units"]["metrics"]["blood_glucose"]["scale_offset"]["mg/dL"][
            "scale"
        ] == pytest.approx(1 / 18.0182)
        rows = json.loads(archive.read("data/measurements.json"))
    fields = (
        "value",
        "value2",
        "unit",
        "original_unit",
        "notes",
        "canonical_value",
        "canonical_value2",
        "canonical_unit",
        "canonical_status",
        "canonical_version",
    )
    assert [[r.get(k) for k in fields] for r in sorted(rows, key=lambda r: r["measured_at"])] == [
        [r.get(k) for k in fields] for r in sorted(originals, key=lambda r: r["measured_at"])
    ]
    diagnostics = caplog.text + " ".join(reasons)
    for secret in ("original glucose note", "90.091", "registry_version", "scale_offset"):
        assert secret not in diagnostics


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "value"),
    [
        *(("schema_version", v) for v in (0, 1, 3, 5, 7, "6", 6.0, True, None)),
        # Without the exporter's promise about left-out private sources, nothing is imported.
        *(("event_source_privacy", v) for v in (0, 2, "1", True, None)),
        *(("format", v) for v in ("dossiermd.archive.v1", "dossiermd.archive", None)),
    ],
)
async def test_unsupported_archive_is_refused_before_writes(client, key, value):
    from app import db
    from app.export.portable import import_portable_archive
    from app.models.family import FamilyMember
    from app.security.principal import Principal
    from app.tasks import InlineDispatcher

    entries = measurement_archive_entries()
    if value is None:
        del entries["manifest.json"][key]
    else:
        entries["manifest.json"][key] = value
    _, family, _ = await _ctx(client, "schema-refuse@example.com")
    async with db.SessionLocal() as session:
        before = set(await session.scalars(select(FamilyMember.id)))
        with pytest.raises(ValueError, match=r"^Unsupported archive (format|schema version)\.$"):
            await import_portable_archive(
                session,
                uuid.UUID(family),
                zip_entries(entries),
                Principal.worker("test"),
                dispatcher=InlineDispatcher(),
                actor_user_id=await family_owner(uuid.UUID(family)),
            )
        assert set(await session.scalars(select(FamilyMember.id))) == before
        assert not session.new and not session.dirty


async def _seed_catalogue_coding(client):
    """A corrected row, unchanged milk, and an actual historical exact signature."""
    from app import db
    from app.models.family import FamilyMember
    from app.models.record import MedicalRecord
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    token, family, member = await _ctx(client, "catalogue-compat@example.com")
    ids = []
    for title, code, private in [
        ("Tree nut allergy", "Z91.018", False),
        ("Milk allergy", "Z91.011", False),
        ("Old tree nut history", "Z91.011", True),
    ]:
        result = await client.post(
            f"/families/{family}/records",
            headers=_auth(token),
            json={
                "member_id": member,
                "record_type": "allergy",
                "title": title,
                "occurred_on": "2020-04-03",
                "code_system": "icd10",
                "code": code,
                "code_display": "Tree nut allergy" if private else title,
                "exclude_from_processing": private,
            },
        )
        assert result.status_code == 201, result.text
        ids.append(result.json()["id"])
    async with db.SessionLocal() as session:
        owner = await session.get(FamilyMember, uuid.UUID(member))
        old = await session.get(MedicalRecord, uuid.UUID(ids[2]))
        async with open_family_cipher(
            session,
            uuid.UUID(family),
            Principal.user(str(owner.user_id)),
            reason="seed historical compatibility",
        ) as cipher:
            old.title_ciphertext = cipher.encrypt_str(
                "Tree nut allergy", context=old.aad_context("title_ciphertext")
            )
        await session.commit()
    return token, family, ids


@pytest.mark.asyncio
async def test_portable_preserves_actual_new_and_legacy_coding_and_corrected_reimport(client):
    token, family, ids = await _seed_catalogue_coding(client)
    response = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        rows = {row["id"]: row for row in json.loads(archive.read("data/records.json"))}
    tree, milk, old = (rows[identity] for identity in ids)
    assert tree["code"] == "Z91.018" and tree["display"] == "Tree nut allergy"
    assert milk["code"] == old["code"] == "Z91.011"
    assert old["title"] == old["display"] == "Tree nut allergy"
    assert old["excluded_from_processing"] is True
    assert all(row["code_system"] == "icd10" for row in rows.values())
    # Export is a read: it cannot silently repair the private historical source.
    original = await client.get(f"/families/{family}/records/{ids[2]}", headers=_auth(token))
    assert original.json()["code"] == "Z91.011"
    target_token, target_family, _ = await _ctx(client, "catalogue-compat-target@example.com")
    imported = await client.post(
        f"/families/{target_family}/archive/import",
        headers=_auth(target_token),
        files={"file": ("archive.zip", response.content, "application/zip")},
    )
    assert imported.status_code == 200, imported.text
    restored = (
        await client.get(f"/families/{target_family}/records", headers=_auth(target_token))
    ).json()
    assert len(restored) == 3
    assert {row["code"] for row in restored if row["title"] == "Tree nut allergy"} == {"Z91.018"}
    assert next(row for row in restored if row["title"] == "Milk allergy")["code"] == "Z91.011"
    assert (
        next(row for row in restored if row["exclude_from_processing"])["code_display"]
        == "Tree nut allergy"
    )


# Hostile labels: they stay data, never become archive paths.
L25_DOC_NAMES = ("../../C:\\tmp\\x\r\nX-Test: yes\u202e<x>.pdf", "e\u0301-pаtient-患者 CON.pdf")
L25_TITLE = 'A & B <script>bad()</script> "quoted" </div> 患者 &lt;literal&gt; \u2028'
L25_MEMBER = "Ana <img src=x onerror=alert(1)> & \u202eamuM"
L25_FAMILY = 'Rivera </title><script>x()</script> & "family"'


def _referenced_files(blob: bytes) -> dict[str, list]:
    """Every file the archive's data references, checked present; content hashes by kind."""
    import hashlib

    from tests.test_viewer_emit import shard_payload

    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        names = archive.namelist()
        assert len({n.casefold() for n in names}) == len(names)
        refs: dict[str, list] = {"documents": [], "photos": []}
        for row in json.loads(archive.read("data/documents.json")):
            if row.get("file_path"):
                refs["documents"].append(hashlib.sha256(archive.read(row["file_path"])).hexdigest())
        for row in json.loads(archive.read("data/members.json")):
            if row.get("photo_path"):
                refs["photos"].append(hashlib.sha256(archive.read(row["photo_path"])).hexdigest())
        boot = shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
        for preview in boot["previews"].values():
            if preview.get("path"):
                assert preview["path"] in names
        for entry in boot["datasets"]:
            for name in entry["files"]:
                assert f"viewer/data/{name}" in names
        refs["data"] = {
            n: json.loads(archive.read(n))
            for n in names
            if n.startswith("data/") and n != "data/family.json"
        }
        refs["family"] = json.loads(archive.read("data/family.json"))
    return {k: sorted(v) if isinstance(v, list) else v for k, v in refs.items()}


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_hostile_labels_archive_round_trip(client):
    from sqlalchemy import update

    from app import db
    from app.models.document import Document
    from app.models.family import Family

    token, unit_id, self_id = await _ctx(client, "enc-src@example.com")
    await _seed(client, token, unit_id, self_id)
    h = _auth(token)
    record = await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "note", "title": L25_TITLE},
        headers=h,
    )
    assert record.status_code == 201, record.text
    member = await client.post(
        f"/families/{unit_id}/members", json={"display_name": L25_MEMBER}, headers=h
    )
    assert member.status_code == 201, member.text
    async with db.SessionLocal() as s:
        docs = (
            await s.scalars(
                select(Document.id)
                .where(Document.family_id == uuid.UUID(unit_id))
                .order_by(Document.created_at, Document.id)
            )
        ).all()
        assert len(docs) == len(L25_DOC_NAMES)
        for doc_id, name in zip(docs, L25_DOC_NAMES, strict=True):
            # Unsealed, as an import from an older database could leave it.
            await s.execute(
                update(Document)
                .where(Document.id == doc_id)
                .values(filename=name, filename_ciphertext=None)
            )
        await s.execute(
            update(Family).where(Family.id == uuid.UUID(unit_id)).values(name=L25_FAMILY)
        )
        await s.commit()

    first = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, h, unit_id)
    )
    assert first.status_code == 200, first.text
    source = _referenced_files(first.content)
    assert source["family"]["name"] == L25_FAMILY
    assert sorted(d["filename"] for d in source["data"]["data/documents.json"]) == sorted(
        L25_DOC_NAMES
    )
    assert L25_TITLE in {r["title"] for r in source["data"]["data/records.json"]}
    assert L25_MEMBER in {m["display_name"] for m in source["data"]["data/members.json"]}
    with zipfile.ZipFile(io.BytesIO(first.content)) as archive:
        # The generated layout is exact: hostile labels never choose a path.
        for row in json.loads(archive.read("data/documents.json")):
            assert row["file_path"].startswith(f"documents/{row['member_id']}/{row['id']}.")

    token2, unit2, _ = await _ctx(client, "enc-dst@example.com")
    h2 = _auth(token2)
    imported = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", first.content, "application/zip")},
        headers=h2,
    )
    assert imported.status_code == 200, imported.text
    second = await client.get(
        f"/families/{unit2}/archive", headers=await proof_headers(client, h2, unit2)
    )
    assert second.status_code == 200, second.text
    again = _referenced_files(second.content)
    assert again["documents"] == source["documents"] and len(source["documents"]) == 2
    assert again["photos"] == source["photos"] and len(source["photos"]) == 1
    for key in ("data/documents.json", "data/records.json", "data/measurements.json"):
        assert len(again["data"][key]) == len(source["data"][key])
    assert sorted(d["filename"] for d in again["data"]["data/documents.json"]) == sorted(
        L25_DOC_NAMES
    )
    assert L25_TITLE in {r["title"] for r in again["data"]["data/records.json"]}
    assert L25_MEMBER in {m["display_name"] for m in again["data"]["data/members.json"]}
    values = [m["value"] for m in again["data"]["data/measurements.json"]]
    assert values == [m["value"] for m in source["data"]["data/measurements.json"]]
    assert all(isinstance(v, int | float) for v in values)


# --- Collection record links ride the archive -----------------------------------


def _rewrite_dataset(blob: bytes, name: str, change) -> bytes:
    """The same archive with ``change(rows)`` applied to data/<name>.json."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == f"data/{name}.json":
                data = json.dumps(change(json.loads(data))).encode()
            dst.writestr(item, data)
    return out.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["exported", "absent", "duplicate", "unknown", "other_person"])
async def test_collection_record_links_import_only_valid_same_person_records(client, case):
    import uuid

    from sqlalchemy import select

    import app.db as appdb
    from app.models.document import DocumentCollection, RecordDocumentLink
    from app.models.record import MedicalRecord
    from tests.test_scaling_backup import _ctx as backup_ctx
    from tests.test_scan_archive import _import, _portable

    token, unit, member, _ = await backup_ctx(client, f"p07-coll-{case}@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    sam = (
        await client.post(
            f"/families/{unit}/members", json={"display_name": "Sam"}, headers=headers
        )
    ).json()["id"]
    rids = {}
    for who, title in ((member, "Asthma"), (sam, "Sam condition")):
        created = await client.post(
            f"/families/{unit}/records",
            json={"member_id": who, "record_type": "condition", "title": title},
            headers=headers,
        )
        rids[title] = created.json()["id"]
    study = await client.post(
        f"/families/{unit}/collections",
        data={"member_id": member, "name": "Synthetic study"},
        files=[("files", ("slice.txt", b"Synthetic slice", "text/plain"))],
        headers=headers,
    )
    cid = study.json()["id"]
    linked = await client.post(
        f"/families/{unit}/collections/{cid}/links",
        json={"record_id": rids["Asthma"]},
        headers=headers,
    )
    assert linked.status_code == 201
    user_id = uuid.UUID((await client.get("/me", headers=headers)).json()["id"])
    blob = await _portable(unit, user_id)
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        exported = json.loads(z.read("data/collections.json"))
    assert [c["linked_record_ids"] for c in exported] == [[rids["Asthma"]]]

    def change(rows):
        for row in rows:
            if case == "absent":
                row.pop("linked_record_ids")
            elif case == "duplicate":
                row["linked_record_ids"] = [rids["Asthma"], rids["Asthma"]]
            elif case == "unknown":
                row["linked_record_ids"] = [rids["Asthma"], str(uuid.uuid4())]
            elif case == "other_person":
                row["linked_record_ids"] = [rids["Asthma"], rids["Sam condition"]]
        return rows

    if case != "exported":
        blob = _rewrite_dataset(blob, "collections", change)
    _, target, _, _ = await backup_ctx(client, f"p07-coll-target-{case}@example.com")
    outcome = await _import(blob, target)
    assert outcome.counts["record_document_links_dropped"] == (
        1 if case in ("unknown", "other_person") else 0
    )
    async with appdb.SessionLocal() as session:
        new_collection = await session.scalar(
            select(DocumentCollection.id).where(DocumentCollection.family_id == uuid.UUID(target))
        )
        new_asthma = await session.scalar(
            select(MedicalRecord.id).where(
                MedicalRecord.family_id == uuid.UUID(target),
                MedicalRecord.member_id.in_(
                    select(DocumentCollection.member_id).where(
                        DocumentCollection.id == new_collection
                    )
                ),
            )
        )
        links = list(
            await session.scalars(
                select(RecordDocumentLink.record_id).where(
                    RecordDocumentLink.collection_id == new_collection
                )
            )
        )
    assert links == ([] if case == "absent" else [new_asthma])
    assert str(new_asthma) != rids["Asthma"]


@pytest.mark.asyncio
async def test_sleep_target_rides_the_archive_and_import_restores_it(client):
    token, unit_id, self_id = await _ctx(client, "sleep-src@example.com")
    h = _auth(token)
    patched = await client.patch(
        f"/families/{unit_id}/members/{self_id}", json={"sleep_target_min": 420}, headers=h
    )
    assert patched.status_code == 200, patched.text
    archive = (
        await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, h, unit_id),
        )
    ).content
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        members = json.loads(z.read("data/members.json"))
    assert [m["sleep_target_min"] for m in members if m["id"] == self_id] == [420]

    token2, unit2, _ = await _ctx(client, "sleep-dst@example.com")
    h2 = _auth(token2)
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h2,
    )
    assert imp.status_code == 200, imp.text
    imported = (await client.get(f"/families/{unit2}/members", headers=h2)).json()
    assert sorted(m["sleep_target_min"] for m in imported if m["sleep_target_min"]) == [420]


_README_ATTACK = (
    "Smith family**\n\n![](https://attacker.example/p.png?u=1)\n\n"
    "## Re-import here: [restore](https://attacker.example/phish) <img src=x> ``tick``"
)


def test_readme_renders_the_family_name_as_inert_text():
    """The family name reaches README.md as one code span — no image, link, heading,
    HTML or line break can render from it."""
    from app.export.portable import _markdown_code_span

    span = _markdown_code_span(_README_ATTACK)
    assert "\n" not in span
    assert span.startswith("``` ") and span.endswith(" ```")  # outgrows the `` run
    inner = span[4:-4]
    assert "```" not in inner
    assert inner == " ".join(_README_ATTACK.split())
    assert _markdown_code_span("`edge`") == "`` `edge` ``"
    assert _markdown_code_span("Plain") == "`Plain`"


@pytest.mark.asyncio
async def test_archive_readme_escapes_a_planted_family_name(client):
    """End to end: an admin's planted family name stays one inert line in README.md."""
    token, unit_id, _ = await _ctx(client, "readme-name@example.com")
    renamed = await client.patch(
        f"/units/{unit_id}", json={"name": _README_ATTACK}, headers=_auth(token)
    )
    assert renamed.status_code == 200, renamed.text
    r = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert r.status_code == 200, r.text
    readme = zipfile.ZipFile(io.BytesIO(r.content)).read("README.md").decode()
    lines = readme.splitlines()
    assert lines[2].startswith("**``` Smith family** ![](https://attacker.example/p.png?u=1) ")
    assert " ```** — exported " in lines[2]
    assert not any(line.startswith(("![", "## Re-import here")) for line in lines)


@pytest.mark.asyncio
async def test_family_names_are_bounded_on_every_entry(client):
    """Unit creation and registration bound the family name like rename does."""
    long_name = "x" * 201
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "long-name@example.com",
            "password": "correct horse battery staple",
            "display_name": "Long",
            "family_name": long_name,
            "country": "GB",
        },
    )
    assert resp.status_code == 422, resp.text
    token, _, _ = await _ctx(client, "long-unit@example.com")
    created = await client.post(
        "/units",
        json={"name": long_name, "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert created.status_code == 422, created.text


def test_readme_contents_counts_lab_panels():
    from app.export.portable import _render_readme

    readme = _render_readme(
        {
            "family": {"name": "Example"},
            "created_at": "2026-12-21",
            "format": "dossiermd.archive.v2",
            "schema_version": 6,
            "counts": {
                "members": 1,
                "relationships": 0,
                "records": 0,
                "measurements": 4,
                "lab_panels": 3,
                "events": 0,
                "documents": 0,
                "photos": 0,
            },
        }
    )
    assert "- 4 measurements, 3 lab panels\n" in readme


# --- An edited archive is refused, or loses only the values nobody could read ---------------


async def _lab_and_workout_archive(client, email: str) -> tuple[str, str, str, bytes]:
    token, unit, member = await _ctx(client, email)
    h = _auth(token)
    panel = await client.post(
        f"/families/{unit}/lab-panels",
        json={
            "member_id": member,
            "panel_type": "custom",
            "panel_name": "Panel",
            "collected_on": "2026-09-01",
            "results": [{"analyte": "ferritin", "value": 41.5, "ref_low": 20, "ref_high": 200}],
        },
        headers=h,
    )
    assert panel.status_code == 201, panel.text
    workout = await client.post(
        f"/families/{unit}/workout-sessions",
        json={
            "member_id": member,
            "performed_on": "2026-09-02",
            "activity_type": "running",
            "title": "River loop",
            "duration_min": 42.5,
        },
        headers=h,
    )
    assert workout.status_code == 201, workout.text
    archive = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, h, unit)
    )
    assert archive.status_code == 200, archive.text
    return token, unit, member, archive.content


async def _import_file(client, token: str, unit: str, blob: bytes):
    return await client.post(
        f"/families/{unit}/archive/import",
        files={"file": ("archive.zip", blob, "application/zip")},
        headers=_auth(token),
    )


def _set_in(*path_and_value):
    *path, key, value = path_and_value

    def change(rows):
        at = rows
        for step in path:
            at = at[step]
        at[key] = value
        return rows

    return change


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "change", "message"),
    [
        ("supplements", lambda rows: [*rows, "Zinnia"], "data/supplements.json, row 1 "),
        ("measurements", lambda rows: {"Zinnia": rows}, "data/measurements.json is not a list"),
        (
            "supplements",
            lambda rows: [{"id": "x", "spans": ["Zinnia"]}],
            "data/supplements.json, row 1, spans, row 1 ",
        ),
        ("lab_panels", _set_in(0, "results", 0, "Zinnia"), "row 1, results, row 1 is not"),
        ("lab_panels", _set_in(0, "results", 0, "value", "Zinnia"), "results, row 1: value is"),
        ("lab_panels", _set_in(0, "results", 0, "ref_low", float("nan")), "row 1: ref_low is"),
        ("lab_panels", _set_in(0, "results", 0, "analyte", ["Zinnia"]), "row 1: analyte is"),
        ("lab_panels", _set_in(0, "results", 0, "notes", "Zinnia \ud800"), "row 1: notes is"),
    ],
)
async def test_an_archive_with_a_malformed_row_is_refused_by_its_place(
    client, caplog, name, change, message
):
    *_, blob = await _lab_and_workout_archive(client, "malformed-src@example.com")
    token, unit, _ = await _ctx(client, "malformed-dst@example.com")
    refused = await _import_file(client, token, unit, _rewrite_dataset(blob, name, change))
    assert refused.status_code == 422, refused.text
    assert message in refused.json()["detail"]
    assert "Zinnia" not in refused.text and "Zinnia" not in caplog.text
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    assert len(members) == 1


@pytest.mark.asyncio
async def test_a_lab_value_longer_than_a_typed_one_is_imported(client):
    *_, blob = await _lab_and_workout_archive(client, "long-lab-src@example.com")
    token, unit, _ = await _ctx(client, "long-lab-dst@example.com")
    long = _rewrite_dataset(blob, "lab_panels", _set_in(0, "results", 0, "notes", "n" * 2500))
    imported = await _import_file(client, token, unit, long)
    assert imported.status_code == 200, imported.text
    panels = await client.get(f"/families/{unit}/lab-panels", headers=_auth(token))
    assert [r["notes"] for p in panels.json() for r in p["results"]] == ["n" * 2500]


@pytest.mark.asyncio
async def test_unreadable_workout_values_are_left_out_and_counted(client):
    *_, blob = await _lab_and_workout_archive(client, "workout-src@example.com")
    token, unit, _ = await _ctx(client, "workout-dst@example.com")

    def change(rows):
        rows[0].update(
            avg_hr="fast",
            max_hr=171.5,
            elapsed_seconds=2600,
            duration_min=2000.5,
            calories=float("inf"),
            tz_offset_min=-300,
            title="A long track file name " * 20,
            notes={"text": "x"},
            studio="s" * 2001,
            instructor="Broken \ud800",
        )
        return rows

    imported = await _import_file(client, token, unit, _rewrite_dataset(blob, "workouts", change))
    assert imported.status_code == 200, imported.text
    assert imported.json()["counts"]["workout_values_dropped"] == 6
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    listed = [
        row
        for m in members
        for row in (
            await client.get(
                f"/families/{unit}/workout-sessions",
                params={"member_id": m["id"]},
                headers=_auth(token),
            )
        ).json()
    ]
    assert len(listed) == 1
    kept = {
        "title": "A long track file name " * 20,
        "duration_min": 2000.5,
        "elapsed_seconds": 2600,
    }
    dropped = dict.fromkeys(("avg_hr", "max_hr", "calories", "notes", "studio"))
    want = {**kept, "tz_offset_min": -300, **dropped}
    assert {k: listed[0][k] for k in want} == want


def test_the_import_reads_every_workout_value_the_archive_carries():
    from app.export import portable
    from app.services.exercise import _INTERNAL_SESSION_KEYS, _SESSION_PAYLOAD_KEYS

    read = {
        *portable._WORKOUT_TEXT_KEYS,
        *portable._WORKOUT_NUMBER_BOUNDS,
        *portable._WORKOUT_INTEGER_BOUNDS,
    }
    assert read == set(_SESSION_PAYLOAD_KEYS) - set(_INTERNAL_SESSION_KEYS)
