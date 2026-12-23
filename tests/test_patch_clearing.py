"""Explicit null clears nullable lab metadata and regimen dates; omission preserves them."""

import datetime
import uuid

import pytest

from app import db
from app.models.lab import LabPanel
from app.models.supplement import Supplement
from app.security.principal import Principal
from app.services.lab import decrypt_panel
from tests.device_transport import open_family_cipher
from tests.test_labs import _auth, _ctx
from tests.test_privacy_archive import _document
from tests.test_supplement_schedule import _events


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["lab_name", "notes", "document_id"])
async def test_lab_patch_null_clears_and_omission_preserves_encrypted_metadata(client, field):
    token, family, member = await _ctx(client, f"lab-clear-{field}@example.com")
    document = await _document(client, token, family, member, private=False)
    response = await client.post(
        f"/families/{family}/lab-panels",
        headers=_auth(token),
        json={
            "member_id": member,
            "panel_type": "custom",
            "panel_name": "Synthetic panel",
            "collected_on": datetime.date.today().isoformat(),
            "lab_name": "Synthetic laboratory",
            "notes": "Synthetic panel notes",
            "document_id": document,
            "results": [{"analyte": "hba1c", "value": 5.2, "unit": "%"}],
        },
    )
    assert response.status_code == 201, response.text
    original = response.json()
    url = f"/families/{family}/lab-panels/{original['id']}"
    unchanged = await client.patch(url, headers=_auth(token), json={"fasting": True})
    assert unchanged.status_code == 200, unchanged.text
    assert unchanged.json() == {**original, "fasting": True}
    cleared = await client.patch(url, headers=_auth(token), json={field: None})
    assert cleared.status_code == 200, cleared.text
    expected = {**original, "fasting": True, field: None}
    assert cleared.json() == expected
    listed = await client.get(f"/families/{family}/lab-panels", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    assert listed.json() == [expected]
    async with db.SessionLocal() as session:
        row = await session.get(LabPanel, uuid.UUID(original["id"]))
        if field in {"lab_name", "notes"}:
            assert getattr(row, f"{field}_ciphertext") is None
        else:
            assert row.document_id is None
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.worker("test"), reason="verify cleared panel"
        ) as cipher:
            content = decrypt_panel(cipher, row)
        assert content.panel_name == original["panel_name"]
        assert content.lab_name == expected["lab_name"]
        assert content.notes == expected["notes"]


@pytest.mark.asyncio
async def test_clearing_lab_metadata_purges_existing_dependent_explanation(client):
    from app.models.record_explanation import RecordExplanation
    from tests.test_record_explanation_lifecycle import _persist, _setup

    ctx, user, ref = await _setup(client, kind="lab_panel")
    async with db.SessionLocal() as session:
        explanation, _, _ = await _persist(session, ctx, user, ref)
        explanation_id = explanation.id
    response = await client.patch(
        f"/families/{ctx[1]}/lab-panels/{ref.id}",
        headers=_auth(ctx[0]),
        json={"lab_name": None},
    )
    assert response.status_code == 200, response.text
    assert response.json()["lab_name"] is None
    async with db.SessionLocal() as session:
        assert await session.get(RecordExplanation, explanation_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("domain", "field"),
    [
        ("lab-panels", f)
        for f in (
            "panel_type",
            "panel_name",
            "collected_on",
            "fasting",
            "source",
            "exclude_from_processing",
        )
    ]
    + [
        ("supplements", f)
        for f in (
            "name",
            "frequency",
            "active",
            "is_course",
            "exclude_from_processing",
            "reminder_days_before",
        )
    ],
)
async def test_lab_and_supplement_required_null_is_422_without_writes(client, domain, field):
    token, family, member = await _ctx(client, f"required-{domain}-{field}@example.com")
    body = {"member_id": member}
    if domain == "lab-panels":
        body.update(panel_type="custom", panel_name="Synthetic panel", collected_on="2026-01-01")
    else:
        body.update(name="Synthetic regimen")
    created = await client.post(f"/families/{family}/{domain}", headers=_auth(token), json=body)
    assert created.status_code == 201, created.text
    before = created.json()
    response = await client.patch(
        f"/families/{family}/{domain}/{before['id']}",
        headers=_auth(token),
        json={field: None, "notes": "Must not be saved"},
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["loc"] == ["body", field]
    listed = await client.get(f"/families/{family}/{domain}", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    assert listed.json() == [before]


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["started_on", "ended_on"])
@pytest.mark.parametrize("legacy", [False, True])
async def test_supplement_date_null_preserves_schedule_and_updates_adherence(client, field, legacy):
    token, family, member = await _ctx(client, f"date-clear-{field}-{legacy}@example.com")
    today = datetime.date.today()
    start = today - datetime.timedelta(days=9)
    end = today - datetime.timedelta(days=2)
    response = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={
            "member_id": member,
            "name": "Synthetic course",
            "started_on": start.isoformat(),
            "ended_on": end.isoformat(),
            "is_course": True,
            "schedule": {
                "pattern": "daily",
                "slots": [{"time": "08:00"}],
                "remind": True,
            },
        },
    )
    assert response.status_code == 201, response.text
    sid = response.json()["id"]
    if legacy:
        async with db.SessionLocal() as session:
            row = await session.get(Supplement, uuid.UUID(sid))
            row.schedule = None
            await session.commit()
    logged = await client.post(
        f"/families/{family}/supplements/{sid}/log",
        headers=_auth(token),
        json={"taken_on": start.isoformat()},
    )
    assert logged.status_code == 201, logged.text
    url = f"/families/{family}/supplements/{sid}"
    before = await client.patch(url, headers=_auth(token), json={"notes": "Synthetic note"})
    assert before.status_code == 200, before.text
    original = before.json()
    events_before = await _events(sid)
    omitted = await client.patch(url, headers=_auth(token), json={})
    assert omitted.status_code == 200, omitted.text
    assert omitted.json() == original
    cleared = await client.patch(url, headers=_auth(token), json={field: None})
    assert cleared.status_code == 200, cleared.text
    out = cleared.json()
    assert out[field] is None
    other = "started_on" if field == "ended_on" else "ended_on"
    assert out[other] == original[other]
    assert out["schedule"] == original["schedule"]
    assert out["notes"] == "Synthetic note"
    assert out["course_complete"] is (field == "started_on")
    if field == "started_on":
        assert out["adherence_30d"] is None
    else:
        # Eight days until the end date; the new period starts today, and today is not over.
        assert out["adherence_30d"] == pytest.approx(1 / 8)
    events = await _events(sid)
    if field == "ended_on":
        # An expired legacy course has no surviving times to derive reminders from.
        assert len(events) == (0 if legacy else 1)
        if events:
            assert events[0].recurrence_until is None
            assert events[0].scheduled_for == today
        assert out["spans"][-1]["ended_on"] is None
    else:
        assert [e.id for e in events] == [e.id for e in events_before]
    listed = await client.get(f"/families/{family}/supplements", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    assert listed.json() == [out]


@pytest.mark.asyncio
async def test_clearing_future_start_rearms_reminders_without_moving_schedule_anchor(client):
    token, family, member = await _ctx(client, "clear-future-start@example.com")
    today = datetime.date.today()
    future = today + datetime.timedelta(days=5)
    response = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={
            "member_id": member,
            "name": "Synthetic regimen",
            "started_on": future.isoformat(),
            "schedule": {"pattern": "daily", "slots": [{"time": "08:00"}], "remind": True},
        },
    )
    assert response.status_code == 201, response.text
    original = response.json()
    assert (await _events(original["id"]))[0].scheduled_for == future
    response = await client.patch(
        f"/families/{family}/supplements/{original['id']}",
        headers=_auth(token),
        json={"started_on": None},
    )
    assert response.status_code == 200, response.text
    assert response.json()["started_on"] is None
    assert response.json()["spans"] == []
    assert response.json()["schedule"] == original["schedule"]
    assert (await _events(original["id"]))[0].scheduled_for == today


@pytest.mark.asyncio
async def test_clearing_current_start_preserves_previous_periods(client):
    token, family, member = await _ctx(client, "clear-start-history@example.com")
    today = datetime.date.today()
    response = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={
            "member_id": member,
            "name": "Synthetic regimen",
            "started_on": (today - datetime.timedelta(days=12)).isoformat(),
        },
    )
    assert response.status_code == 201, response.text
    url = f"/families/{family}/supplements/{response.json()['id']}"
    stopped = await client.patch(
        url,
        headers=_auth(token),
        json={"active": False, "ended_on": (today - datetime.timedelta(days=8)).isoformat()},
    )
    assert stopped.status_code == 200, stopped.text
    restarted = await client.patch(url, headers=_auth(token), json={"active": True})
    assert restarted.status_code == 200, restarted.text
    spans = restarted.json()["spans"]
    assert len(spans) == 2
    cleared = await client.patch(url, headers=_auth(token), json={"started_on": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["started_on"] is None
    assert cleared.json()["spans"] == spans[:-1]
    for patch in ({"ended_on": None}, {"is_course": False}):
        edited = await client.patch(url, headers=_auth(token), json=patch)
        assert edited.status_code == 200, edited.text
        assert edited.json()["spans"] == spans[:-1]
    edited = await client.patch(url, headers=_auth(token), json={"started_on": today.isoformat()})
    assert edited.status_code == 200, edited.text
    assert edited.json()["spans"] == spans[:-1] + [
        {"started_on": today.isoformat(), "ended_on": None}
    ]
