"""Cause of death captured inline when marking a relative deceased.

Instead of a passive "you should record it" note, the deceased flow accepts a cause of death
and the server stores it as a (by default hereditary) condition record — so it flows into
hereditary risk, family history and export. Only fires on the transition to deceased.
"""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "U",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, unit_id


async def _records(client, token, unit_id, member_id):
    return (
        await client.get(f"/families/{unit_id}/records?member_id={member_id}", headers=_auth(token))
    ).json()


@pytest.mark.asyncio
async def test_marking_deceased_records_cause_as_hereditary_condition(client):
    token, unit_id = await _ctx(client, "cod-a@example.com")
    gran = (
        await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": "Gran", "sex": "female"},
            headers=_auth(token),
        )
    ).json()
    gid = gran["id"]
    assert len(await _records(client, token, unit_id, gid)) == 0

    r = await client.patch(
        f"/families/{unit_id}/members/{gid}",
        json={
            "is_deceased": True,
            "deceased_on": "2020-06-01",
            "cause_of_death": "Breast cancer",
        },
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["is_deceased"] is True

    recs = await _records(client, token, unit_id, gid)
    assert len(recs) == 1
    rec = recs[0]
    assert rec["record_type"] == "condition"
    assert rec["title"] == "Breast cancer"
    assert rec["is_hereditary"] is True
    assert rec["occurred_on"] == "2020-06-01"
    assert rec["occurred_on_approximate"] is True
    assert rec["body"] == "Cause of death"


@pytest.mark.asyncio
async def test_cause_can_be_non_hereditary(client):
    token, unit_id = await _ctx(client, "cod-b@example.com")
    gp = (
        await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": "Grandpa", "sex": "male"},
            headers=_auth(token),
        )
    ).json()
    r = await client.patch(
        f"/families/{unit_id}/members/{gp['id']}",
        json={
            "is_deceased": True,
            "cause_of_death": "Car accident",
            "cause_of_death_hereditary": False,
        },
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    recs = await _records(client, token, unit_id, gp["id"])
    assert len(recs) == 1
    assert recs[0]["title"] == "Car accident"
    assert recs[0]["is_hereditary"] is False


@pytest.mark.asyncio
async def test_no_record_without_cause_or_when_not_a_transition(client):
    token, unit_id = await _ctx(client, "cod-c@example.com")
    m = (
        await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": "Aunt", "sex": "female"},
            headers=_auth(token),
        )
    ).json()
    mid = m["id"]

    # Marking deceased with NO cause → no record.
    await client.patch(
        f"/families/{unit_id}/members/{mid}",
        json={"is_deceased": True},
        headers=_auth(token),
    )
    assert len(await _records(client, token, unit_id, mid)) == 0

    # Editing an ALREADY-deceased person with a cause → no new record (not a transition).
    await client.patch(
        f"/families/{unit_id}/members/{mid}",
        json={"cause_of_death": "Late diagnosis", "display_name": "Great Aunt"},
        headers=_auth(token),
    )
    assert len(await _records(client, token, unit_id, mid)) == 0


@pytest.mark.asyncio
async def test_deceased_on_approximate_round_trips(client):
    token, unit_id = await _ctx(client, "cod-approx@example.com")
    m = (
        await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": "Nan", "sex": "female"},
            headers=_auth(token),
        )
    ).json()
    assert m["deceased_on_approximate"] is False  # default

    r = await client.patch(
        f"/families/{unit_id}/members/{m['id']}",
        json={"is_deceased": True, "deceased_on": "1990-01-01", "deceased_on_approximate": True},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["deceased_on_approximate"] is True

    # A fresh GET (another device) reflects it.
    got = (await client.get(f"/families/{unit_id}/members/{m['id']}", headers=_auth(token))).json()
    assert got["deceased_on_approximate"] is True

    # The flag can be cleared without touching the date.
    r = await client.patch(
        f"/families/{unit_id}/members/{m['id']}",
        json={"deceased_on_approximate": False},
        headers=_auth(token),
    )
    assert r.json()["deceased_on_approximate"] is False
    assert r.json()["deceased_on"] == "1990-01-01"


@pytest.mark.asyncio
async def test_create_deceased_member_with_cause_records_condition(client):
    token, unit_id = await _ctx(client, "cod-d@example.com")
    created = await client.post(
        f"/families/{unit_id}/members",
        json={
            "display_name": "Great-grandad",
            "sex": "male",
            "is_deceased": True,
            "deceased_on": "1975-03-02",
            "cause_of_death": "Heart attack",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    recs = await _records(client, token, unit_id, created.json()["id"])
    assert len(recs) == 1
    assert recs[0]["title"] == "Heart attack"
    assert recs[0]["record_type"] == "condition"
    assert recs[0]["is_hereditary"] is True
