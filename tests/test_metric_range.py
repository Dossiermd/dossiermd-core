"""Per-person reference ranges: upsert, list, replace, delete, and IDOR safety."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _context(client, email: str):
    body = await _register(client, email)
    token = body["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_member = next(m for m in members if m["is_self"])
    return token, unit_id, self_member["id"]


@pytest.mark.asyncio
async def test_metric_range_crud(client):
    token, unit_id, me = await _context(client, "ranges@example.com")

    # No overrides initially.
    resp = await client.get(f"/families/{unit_id}/metric-ranges", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    assert resp.json() == []

    # Set a glucose range with a target.
    resp = await client.put(
        f"/families/{unit_id}/metric-ranges",
        json={
            "member_id": me,
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "low": 4.0,
            "high": 7.0,
            "target": 5.5,
        },
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    row = resp.json()
    assert row["low"] == 4.0 and row["high"] == 7.0 and row["target"] == 5.5
    range_id = row["id"]

    # Listing returns it, scoped by member.
    resp = await client.get(
        f"/families/{unit_id}/metric-ranges",
        params={"member_id": me},
        headers=_auth(token),
    )
    assert len(resp.json()) == 1

    # Upserting the same metric REPLACES rather than duplicating.
    resp = await client.put(
        f"/families/{unit_id}/metric-ranges",
        json={
            "member_id": me,
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "low": 3.9,
            "high": 10.0,
        },
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["id"] == range_id  # same row
    assert resp.json()["high"] == 10.0
    assert resp.json()["target"] is None
    resp = await client.get(f"/families/{unit_id}/metric-ranges", headers=_auth(token))
    assert len(resp.json()) == 1

    # Delete reverts to default.
    resp = await client.delete(
        f"/families/{unit_id}/metric-ranges/{range_id}", headers=_auth(token)
    )
    assert resp.status_code == 204, resp.text
    resp = await client.get(f"/families/{unit_id}/metric-ranges", headers=_auth(token))
    assert resp.json() == []


@pytest.mark.asyncio
async def test_metric_range_rejects_empty_and_inverted(client):
    token, unit_id, me = await _context(client, "bad-ranges@example.com")

    # All of low/high/target omitted → 422.
    resp = await client.put(
        f"/families/{unit_id}/metric-ranges",
        json={"member_id": me, "metric_type": "heart_rate"},
        headers=_auth(token),
    )
    assert resp.status_code == 422, resp.text

    # low > high → 422.
    resp = await client.put(
        f"/families/{unit_id}/metric-ranges",
        json={"member_id": me, "metric_type": "heart_rate", "low": 100, "high": 60},
        headers=_auth(token),
    )
    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_metric_range_isolated_per_family(client):
    a_token, a_unit, a_me = await _context(client, "a-ranges@example.com")
    b_token, b_unit, b_me = await _context(client, "b-ranges@example.com")

    set_resp = await client.put(
        f"/families/{a_unit}/metric-ranges",
        json={"member_id": a_me, "metric_type": "bmi", "low": 18.5, "high": 24.9},
        headers=_auth(a_token),
    )
    assert set_resp.status_code == 200, set_resp.text
    a_range_id = set_resp.json()["id"]

    # B cannot see A's overrides.
    resp = await client.get(f"/families/{b_unit}/metric-ranges", headers=_auth(b_token))
    assert resp.json() == []

    # B cannot delete A's override via B's family path.
    resp = await client.delete(
        f"/families/{b_unit}/metric-ranges/{a_range_id}", headers=_auth(b_token)
    )
    assert resp.status_code == 404, resp.text

    # B cannot set a range for A's member.
    resp = await client.put(
        f"/families/{b_unit}/metric-ranges",
        json={"member_id": a_me, "metric_type": "bmi", "low": 1, "high": 2},
        headers=_auth(b_token),
    )
    assert resp.status_code == 404, resp.text


@pytest.mark.asyncio
async def test_metric_favorite_pin_and_band_independence(client):
    """A favourite is a second facet of the same row: it can exist without a band, survives a
    band edit, and unstarring a band-less row removes it; 'use default' (delete) keeps a star."""
    token, unit_id, me = await _context(client, "fav@example.com")
    h = _auth(token)

    def _fav(favorite: bool):
        return client.put(
            f"/families/{unit_id}/metric-ranges/favorite",
            json={"member_id": me, "metric_type": "weight", "favorite": favorite},
            headers=h,
        )

    # Favourite a metric with no band → a favourite-only row (band null).
    r = await _fav(True)
    assert r.status_code == 200, r.text
    assert r.json()["favorite"] is True and r.json()["low"] is None
    rows = (await client.get(f"/families/{unit_id}/metric-ranges", headers=h)).json()
    assert len(rows) == 1 and rows[0]["favorite"] is True

    # Setting a band on the same series keeps the star.
    await client.put(
        f"/families/{unit_id}/metric-ranges",
        json={"member_id": me, "metric_type": "weight", "low": 60, "high": 80},
        headers=h,
    )
    row = (await client.get(f"/families/{unit_id}/metric-ranges", headers=h)).json()[0]
    assert row["favorite"] is True and row["low"] == 60

    # "Use default" (delete) on a favourited row clears the band but KEEPS the star.
    del_resp = await client.delete(f"/families/{unit_id}/metric-ranges/{row['id']}", headers=h)
    assert del_resp.status_code == 204
    row = (await client.get(f"/families/{unit_id}/metric-ranges", headers=h)).json()[0]
    assert row["favorite"] is True and row["low"] is None

    # Unfavourite the band-less row → it's removed entirely.
    r = await _fav(False)
    assert r.status_code == 200
    assert (await client.get(f"/families/{unit_id}/metric-ranges", headers=h)).json() == []


@pytest.mark.asyncio
async def test_metric_range_diastolic_band_round_trips_and_replaces(client):
    """The diastolic band rides the same row. PUT REPLACES the row, so a body that omits
    value2 CLEARS a stored diastolic band — which is why every client editor must send it
    back on a blood-pressure save, or a systolic edit silently wipes it."""
    token, unit_id, me = await _context(client, "bp-range@example.com")
    h = _auth(token)

    def _put(**band):
        return client.put(
            f"/families/{unit_id}/metric-ranges",
            json={"member_id": me, "metric_type": "blood_pressure", "unit": "mmHg", **band},
            headers=h,
        )

    r = await _put(low=90, high=130, value2_low=65, value2_high=85)
    assert r.status_code == 200, r.text
    assert (r.json()["value2_low"], r.json()["value2_high"]) == (65, 85)
    rows = (await client.get(f"/families/{unit_id}/metric-ranges", headers=h)).json()
    assert len(rows) == 1
    assert (rows[0]["low"], rows[0]["high"]) == (90, 130)
    assert (rows[0]["value2_low"], rows[0]["value2_high"]) == (65, 85)

    # Omitting value2 clears it — replace semantics, pinned.
    r = await _put(low=90, high=130)
    assert r.status_code == 200, r.text
    assert (r.json()["value2_low"], r.json()["value2_high"]) == (None, None)
    row = (await client.get(f"/families/{unit_id}/metric-ranges", headers=h)).json()[0]
    assert (row["value2_low"], row["value2_high"]) == (None, None)

    # A diastolic-only body satisfies the at-least-one rule.
    r = await _put(value2_low=65, value2_high=85)
    assert r.status_code == 200, r.text
    assert (r.json()["value2_low"], r.json()["value2_high"]) == (65, 85)
    assert (r.json()["low"], r.json()["high"]) == (None, None)

    # An inverted diastolic band is refused, and the stored row is untouched.
    r = await _put(low=90, high=130, value2_low=90, value2_high=60)
    assert r.status_code == 422, r.text
    row = (await client.get(f"/families/{unit_id}/metric-ranges", headers=h)).json()[0]
    assert (row["value2_low"], row["value2_high"]) == (65, 85)


@pytest.mark.asyncio
async def test_delete_of_a_favourite_clears_the_diastolic_band_too(client):
    """ "Remove my range" on a starred blood-pressure series clears BOTH bands and keeps the
    star; a diastolic-only personal band must not survive and keep judging readings."""
    token, unit_id, me = await _context(client, "bp-fav-del@example.com")
    h = _auth(token)
    base = f"/families/{unit_id}/metric-ranges"
    assert (
        await client.put(
            f"{base}/favorite",
            json={"member_id": me, "metric_type": "blood_pressure", "favorite": True},
            headers=h,
        )
    ).status_code == 200
    # A diastolic-only personal band (the systolic side stays blank).
    r = await client.put(
        base,
        json={
            "member_id": me,
            "metric_type": "blood_pressure",
            "unit": "mmHg",
            "value2_low": 60,
            "value2_high": 80,
        },
        headers=h,
    )
    assert r.status_code == 200, r.text
    row = (await client.get(base, headers=h)).json()[0]
    assert row["favorite"] is True and (row["value2_low"], row["value2_high"]) == (60, 80)

    assert (await client.delete(f"{base}/{row['id']}", headers=h)).status_code == 204
    row = (await client.get(base, headers=h)).json()[0]
    assert row["favorite"] is True
    assert (row["unit"], row["low"], row["high"], row["target"]) == (None, None, None, None)
    assert (row["value2_low"], row["value2_high"]) == (None, None)
