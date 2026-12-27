"""Supplement span history — the record of WHEN a regimen item was actually being taken.

`Supplement.started_on`/`ended_on` describe only the CURRENT span; reactivation clears
`ended_on` by design (app/services/supplement.py). `SupplementSpan` keeps the history those
two columns cannot hold, so a chart overlay can show a stop-then-restart truthfully instead
of one unbroken band.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import update

import app.db as _db
from app.models.supplement import Supplement, SupplementSpan
from tests.account_acceptance import valid_acceptance


def _auth(t: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {t}"}


async def _ctx(client, email: str):
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "Span",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    unit = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    me = next(m for m in members if m["is_self"])["id"]
    return token, unit, me


@pytest.mark.asyncio
async def test_creating_a_supplement_opens_one_span(client):
    token, unit, me = await _ctx(client, "span-create@example.com")
    h = _auth(token)
    r = await client.post(
        f"/families/{unit}/supplements",
        json={
            "member_id": me,
            "name": "Lisinopril",
            "frequency": "daily",
            "started_on": "2026-01-10",
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    spans = r.json()["spans"]
    assert len(spans) == 1
    assert spans[0]["started_on"] == "2026-01-10"
    assert spans[0]["ended_on"] is None


@pytest.mark.asyncio
async def test_stop_then_restart_keeps_both_periods(client):
    """The whole point: reactivation must not erase the period that came before it."""
    token, unit, me = await _ctx(client, "span-restart@example.com")
    h = _auth(token)
    sid = (
        await client.post(
            f"/families/{unit}/supplements",
            json={
                "member_id": me,
                "name": "Sertraline",
                "frequency": "daily",
                "started_on": "2026-01-10",
            },
            headers=h,
        )
    ).json()["id"]

    # Stop it in March...
    await client.patch(
        f"/families/{unit}/supplements/{sid}",
        json={"active": False, "ended_on": "2026-03-15"},
        headers=h,
    )
    # ...and restart it.
    r = await client.patch(f"/families/{unit}/supplements/{sid}", json={"active": True}, headers=h)
    assert r.status_code == 200, r.text
    body = r.json()

    # Existing behaviour is preserved exactly (tests/test_medications.py).
    assert body["ended_on"] is None

    # ...but the history is now recoverable.
    spans = body["spans"]
    assert len(spans) == 2
    assert spans[0]["started_on"] == "2026-01-10"
    assert spans[0]["ended_on"] == "2026-03-15"
    assert spans[1]["ended_on"] is None
    assert spans[1]["started_on"] > "2026-03-15"


@pytest.mark.asyncio
async def test_course_span_carries_its_planned_end(client):
    token, unit, me = await _ctx(client, "span-course@example.com")
    h = _auth(token)
    r = await client.post(
        f"/families/{unit}/supplements",
        json={
            "member_id": me,
            "name": "Amoxicillin",
            "frequency": "thrice_daily",
            "is_course": True,
            "started_on": "2026-02-01",
            "ended_on": "2026-02-07",
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    spans = r.json()["spans"]
    assert len(spans) == 1
    assert (spans[0]["started_on"], spans[0]["ended_on"]) == ("2026-02-01", "2026-02-07")


@pytest.mark.asyncio
async def test_editing_dates_adjusts_the_current_period(client):
    token, unit, me = await _ctx(client, "span-edit@example.com")
    h = _auth(token)
    sid = (
        await client.post(
            f"/families/{unit}/supplements",
            json={
                "member_id": me,
                "name": "Magnesium",
                "frequency": "daily",
                "started_on": "2026-01-10",
            },
            headers=h,
        )
    ).json()["id"]
    r = await client.patch(
        f"/families/{unit}/supplements/{sid}", json={"started_on": "2026-01-01"}, headers=h
    )
    assert r.status_code == 200, r.text
    spans = r.json()["spans"]
    assert len(spans) == 1
    assert spans[0]["started_on"] == "2026-01-01"


@pytest.mark.asyncio
async def test_deactivating_closes_the_open_period(client):
    token, unit, me = await _ctx(client, "span-stop@example.com")
    h = _auth(token)
    sid = (
        await client.post(
            f"/families/{unit}/supplements",
            json={
                "member_id": me,
                "name": "Ibuprofen",
                "frequency": "daily",
                "started_on": "2026-01-10",
            },
            headers=h,
        )
    ).json()["id"]
    r = await client.patch(
        f"/families/{unit}/supplements/{sid}",
        json={"active": False, "ended_on": "2026-02-02"},
        headers=h,
    )
    spans = r.json()["spans"]
    assert len(spans) == 1
    assert spans[0]["ended_on"] == "2026-02-02"


# --- an end before the start is refused -------------------------------------------------

_END_REFUSED = "The end date can't be before the start date."


async def _add(client, h, unit, me, **fields):
    return await client.post(
        f"/families/{unit}/supplements",
        json={"member_id": me, "name": "Amoxicillin", "kind": "medication", **fields},
        headers=h,
    )


async def _item(client, h, unit, sid):
    rows = await client.get(f"/families/{unit}/supplements?include_inactive=true", headers=h)
    return next(s for s in rows.json() if s["id"] == sid)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "dates",
    [
        {"started_on": "2026-03-10", "ended_on": "2026-03-09"},
        {"started_on": "2026-03-10", "ended_on": "2026-03-09", "is_course": False},
        {"ended_on": "2020-01-01"},  # no start sent: it starts today
    ],
)
async def test_adding_an_item_that_ends_before_it_starts_is_refused(client, dates):
    token, unit, me = await _ctx(client, "span-reversed-add@example.com")
    h = _auth(token)
    r = await _add(client, h, unit, me, **{"is_course": True, **dates})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == _END_REFUSED
    listed = await client.get(f"/families/{unit}/supplements?include_inactive=true", headers=h)
    assert listed.json() == []


@pytest.mark.asyncio
async def test_a_one_day_course_is_accepted(client):
    token, unit, me = await _ctx(client, "span-one-day@example.com")
    r = await _add(
        client,
        _auth(token),
        unit,
        me,
        is_course=True,
        started_on="2026-03-10",
        ended_on="2026-03-10",
    )
    assert r.status_code == 201, r.text
    assert r.json()["spans"] == [{"started_on": "2026-03-10", "ended_on": "2026-03-10"}]


@pytest.mark.asyncio
async def test_an_edit_is_checked_against_the_stored_dates(client):
    """A PATCH may send only one of the two dates."""
    token, unit, me = await _ctx(client, "span-reversed-edit@example.com")
    h = _auth(token)
    dates = {"started_on": "2026-03-10", "ended_on": "2026-03-16"}
    sid = (await _add(client, h, unit, me, is_course=True, **dates)).json()["id"]
    url = f"/families/{unit}/supplements/{sid}"
    for bad in (
        {"ended_on": "2026-03-09"},
        {"started_on": "2026-03-17"},
    ):
        r = await client.patch(url, json={**bad, "notes": "changed"}, headers=h)
        assert (r.status_code, r.json()["detail"]) == (422, _END_REFUSED), bad
        item = await _item(client, h, unit, sid)
        assert {k: item[k] for k in dates} == dates
        assert item["spans"] == [dates]
        assert item["active"] and not item["notes"]
    r = await client.patch(url, json={"ended_on": "2026-03-10"}, headers=h)
    assert r.status_code == 200, r.text
    # Becoming ongoing drops the stored end, so a later start is fine.
    r = await client.patch(url, json={"is_course": False, "started_on": "2026-03-20"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["ended_on"] is None


@pytest.mark.asyncio
async def test_a_restarted_course_cannot_end_before_its_current_period(client):
    token, unit, me = await _ctx(client, "span-reversed-restart@example.com")
    h = _auth(token)
    sid = (
        await _add(
            client, h, unit, me, is_course=True, started_on="2026-01-01", ended_on="2026-01-07"
        )
    ).json()["id"]
    url = f"/families/{unit}/supplements/{sid}"
    r = await client.patch(url, json={"ended_on": "2099-01-01"}, headers=h)
    assert r.status_code == 200, r.text
    assert len(r.json()["spans"]) == 2
    # After the first start, but before the period it would close.
    r = await client.patch(url, json={"ended_on": "2026-02-01"}, headers=h)
    assert (r.status_code, r.json()["detail"]) == (422, _END_REFUSED)


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", [{}, {"ended_on": "2026-03-01"}], ids=["now", "older app"])
async def test_an_item_can_be_stopped_before_it_starts(client, sent):
    """Such a stop says the item never began: refusing it would leave its reminders armed."""
    token, unit, me = await _ctx(client, "span-stop-early@example.com")
    h = _auth(token)
    sid = (await _add(client, h, unit, me, started_on="2099-01-10")).json()["id"]
    url = f"/families/{unit}/supplements/{sid}"
    r = await client.patch(url, json={"active": False, **sent}, headers=h)
    assert r.status_code == 200, r.text
    assert not r.json()["active"]
    assert r.json()["ended_on"] < "2099-01-10"

    # Restarted ahead of its planned start, it still begins then.
    r = await client.patch(url, json={"active": True}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["spans"][-1] == {"started_on": "2099-01-10", "ended_on": None}
    r = await client.patch(url, json={"is_course": True, "ended_on": "2099-01-09"}, headers=h)
    assert (r.status_code, r.json()["detail"]) == (422, _END_REFUSED)
    r = await client.patch(url, json={"is_course": True, "ended_on": "2099-01-16"}, headers=h)
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_repeating_a_stop_does_not_let_reversed_dates_in(client):
    token, unit, me = await _ctx(client, "span-restop@example.com")
    h = _auth(token)
    sid = (await _add(client, h, unit, me, started_on="2026-03-10")).json()["id"]
    url = f"/families/{unit}/supplements/{sid}"
    stopped = (await client.patch(url, json={"active": False}, headers=h)).json()
    r = await client.patch(url, json={"active": False, "ended_on": "2026-01-01"}, headers=h)
    assert (r.status_code, r.json()["detail"]) == (422, _END_REFUSED)
    assert (await _item(client, h, unit, sid))["spans"] == stopped["spans"]


@pytest.mark.asyncio
async def test_an_item_stored_with_reversed_dates_can_still_be_edited(client):
    """Such rows exist from before the check: an unrelated edit echoes their dates."""
    token, unit, me = await _ctx(client, "span-reversed-stored@example.com")
    h = _auth(token)
    sid = (
        await _add(
            client, h, unit, me, is_course=True, started_on="2026-03-10", ended_on="2026-03-16"
        )
    ).json()["id"]
    async with _db.SessionLocal() as session:
        for model, key in (
            (Supplement, Supplement.id),
            (SupplementSpan, SupplementSpan.supplement_id),
        ):
            await session.execute(
                update(model)
                .where(key == uuid.UUID(sid))
                .values(ended_on=datetime.date(2026, 3, 1))
            )
        await session.commit()
    url = f"/families/{unit}/supplements/{sid}"
    echo = {"started_on": "2026-03-10", "ended_on": "2026-03-01", "is_course": True}
    r = await client.patch(url, json={**echo, "notes": "with water"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["notes"] == "with water"
