"""Ad-hoc dose log + measurement chart annotations: CRUD, decryption, isolation."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance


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
    unit = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit, self_id


@pytest.mark.asyncio
async def test_dose_log_crud(client):
    token, unit, me = await _ctx(client, "dose@example.com")

    created = await client.post(
        f"/families/{unit}/doses",
        json={
            "member_id": me,
            "name": "Insulin (rapid)",
            "amount": 8,
            "unit": "units",
            "kind": "insulin",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    assert created.json()["name"] == "Insulin (rapid)"
    assert created.json()["amount"] == 8

    await client.post(
        f"/families/{unit}/doses",
        json={
            "member_id": me,
            "name": "Ibuprofen",
            "amount": 400,
            "unit": "mg",
            "kind": "medication",
        },
        headers=_auth(token),
    )

    # All doses (decrypted), newest first.
    listed = await client.get(
        f"/families/{unit}/doses", params={"member_id": me}, headers=_auth(token)
    )
    assert listed.status_code == 200, listed.text
    names = [d["name"] for d in listed.json()]
    assert "Insulin (rapid)" in names and "Ibuprofen" in names

    # Filter by kind=insulin (feeds the insulin chart).
    insulin = await client.get(
        f"/families/{unit}/doses", params={"member_id": me, "kind": "insulin"}, headers=_auth(token)
    )
    assert [d["name"] for d in insulin.json()] == ["Insulin (rapid)"]

    dose_id = created.json()["id"]
    deleted = await client.delete(f"/families/{unit}/doses/{dose_id}", headers=_auth(token))
    assert deleted.status_code == 204
    remaining = await client.get(f"/families/{unit}/doses", headers=_auth(token))
    assert [d["name"] for d in remaining.json()] == ["Ibuprofen"]


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", ["0", "-0.0", "-6", "NaN", "Infinity", "1e999"])
async def test_a_dose_amount_must_be_finite_and_above_zero(client, amount):
    """Sent as raw JSON: the client library refuses to write NaN or Infinity itself."""
    token, unit, me = await _ctx(client, "dose-amount@example.com")
    headers = _auth(token) | {"content-type": "application/json"}

    logged = await client.post(
        f"/families/{unit}/doses",
        content=f'{{"member_id": "{me}", "name": "Ibuprofen", "amount": {amount}}}',
        headers=headers,
    )
    assert logged.status_code == 422, logged.text

    action = (
        f'{{"kind": "dose", "member_id": "{me}", "dose_name": "Ibuprofen", '
        f'"dose_amount": {amount}}}'
    )
    for path, body in (("apply", action), ("apply-batch", f'{{"actions": [{action}]}}')):
        spoken = await client.post(
            f"/families/{unit}/voice-intent/{path}", content=body, headers=headers
        )
        assert spoken.status_code == 422, spoken.text

    assert (await client.get(f"/families/{unit}/doses", headers=headers)).json() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"amount": None}])
async def test_a_blank_dose_amount_is_stored_without_an_amount(client, body):
    token, unit, me = await _ctx(client, "dose-blank@example.com")
    logged = await client.post(
        f"/families/{unit}/doses",
        json={"member_id": me, "name": "Ibuprofen"} | body,
        headers=_auth(token),
    )
    assert logged.status_code == 201, logged.text
    spoken = await client.post(
        f"/families/{unit}/voice-intent/apply",
        json={"kind": "dose", "member_id": me, "dose_name": "Ibuprofen"}
        | ({"dose_amount": None} if body else {}),
        headers=_auth(token),
    )
    assert spoken.status_code == 200, spoken.text
    listed = (await client.get(f"/families/{unit}/doses", headers=_auth(token))).json()
    assert [d["amount"] for d in listed] == [None, None]


@pytest.mark.asyncio
async def test_annotation_crud(client):
    token, unit, me = await _ctx(client, "annot@example.com")

    created = await client.post(
        f"/families/{unit}/measurement-annotations",
        json={
            "member_id": me,
            "metric_type": "blood_glucose",
            "at": "2026-06-01T09:00:00Z",
            "note": "Started insulin",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    assert created.json()["note"] == "Started insulin"

    # Scoped by metric.
    listed = await client.get(
        f"/families/{unit}/measurement-annotations",
        params={"member_id": me, "metric_type": "blood_glucose"},
        headers=_auth(token),
    )
    assert len(listed.json()) == 1
    assert listed.json()[0]["note"] == "Started insulin"

    # A different metric has none.
    other = await client.get(
        f"/families/{unit}/measurement-annotations",
        params={"member_id": me, "metric_type": "weight"},
        headers=_auth(token),
    )
    assert other.json() == []

    aid = created.json()["id"]
    assert (
        await client.delete(f"/families/{unit}/measurement-annotations/{aid}", headers=_auth(token))
    ).status_code == 204


@pytest.mark.asyncio
async def test_doses_isolated_per_family(client):
    a_token, a_unit, a_me = await _ctx(client, "dose-a@example.com")
    b_token, b_unit, _b = await _ctx(client, "dose-b@example.com")
    made = await client.post(
        f"/families/{a_unit}/doses",
        json={
            "member_id": a_me,
            "name": "Insulin",
            "amount": 5,
            "unit": "units",
            "kind": "insulin",
        },
        headers=_auth(a_token),
    )
    assert (await client.get(f"/families/{b_unit}/doses", headers=_auth(b_token))).json() == []
    resp = await client.delete(
        f"/families/{b_unit}/doses/{made.json()['id']}", headers=_auth(b_token)
    )
    assert resp.status_code == 404
