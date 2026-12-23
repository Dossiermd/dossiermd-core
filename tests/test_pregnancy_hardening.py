"""Pregnancy consistency rules, and the IDOR guards the cycle endpoints never had a test for.

`PregnancyCreate` carried a comment saying "at least one should be supplied" for
due_date/last_period_date with nothing enforcing it, and nothing stopped a member having two
simultaneously-active pregnancies — the clients just take `.some(p => p.active)` and would show
whichever came first.
"""

from __future__ import annotations

import datetime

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
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


def _day(offset: int) -> str:
    return (datetime.date.today() + datetime.timedelta(days=offset)).isoformat()


@pytest.mark.asyncio
async def test_pregnancy_requires_at_least_one_date(client):
    """Neither date means no gestational age — the page would render an empty shell forever."""
    token, unit, me = await _ctx(client, "pregnodate@example.com")
    r = await client.post(
        f"/families/{unit}/pregnancies",
        json={"member_id": me},
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_pregnancy_rejects_implausible_last_period_date(client):
    """An LMP two years back isn't a pregnancy, it's a typo — and it would render "week 104
    of 40"."""
    token, unit, me = await _ctx(client, "pregoldlmp@example.com")
    r = await client.post(
        f"/families/{unit}/pregnancies",
        json={"member_id": me, "last_period_date": _day(-730)},
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_pregnancy_rejects_future_last_period_date(client):
    token, unit, me = await _ctx(client, "pregfuturelmp@example.com")
    r = await client.post(
        f"/families/{unit}/pregnancies",
        json={"member_id": me, "last_period_date": _day(5)},
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_one_active_pregnancy_per_member(client):
    """A second active pregnancy for the same person is rejected rather than silently shadowing
    the first."""
    token, unit, me = await _ctx(client, "pregdouble@example.com")
    h = _auth(token)
    first = await client.post(
        f"/families/{unit}/pregnancies",
        json={"member_id": me, "last_period_date": _day(-60)},
        headers=h,
    )
    assert first.status_code == 201, first.text

    second = await client.post(
        f"/families/{unit}/pregnancies",
        json={"member_id": me, "last_period_date": _day(-30)},
        headers=h,
    )
    assert second.status_code == 409, second.text

    # Ending the first frees the slot.
    ended = await client.patch(
        f"/families/{unit}/pregnancies/{first.json()['id']}",
        json={"active": False, "ended_on": _day(0)},
        headers=h,
    )
    assert ended.status_code == 200, ended.text
    third = await client.post(
        f"/families/{unit}/pregnancies",
        json={"member_id": me, "last_period_date": _day(-30)},
        headers=h,
    )
    assert third.status_code == 201, third.text


@pytest.mark.asyncio
async def test_patch_pregnancy_preserves_an_unsent_note(client):
    """PATCH without `notes` must not report the stored note as gone — a client caching the
    response would show it deleted."""
    token, unit, me = await _ctx(client, "pregnote@example.com")
    h = _auth(token)
    created = await client.post(
        f"/families/{unit}/pregnancies",
        json={"member_id": me, "last_period_date": _day(-60), "notes": "KEEPMENOTE"},
        headers=h,
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    patched = await client.patch(
        f"/families/{unit}/pregnancies/{pid}",
        json={"due_date": _day(200)},
        headers=h,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["notes"] == "KEEPMENOTE"


@pytest.mark.asyncio
async def test_cycle_log_rejects_a_foreign_member(client):
    """IDOR: a member id from another unit must 404, not write into this one."""
    token_a, unit_a, _me_a = await _ctx(client, "idor-a@example.com")
    _token_b, _unit_b, me_b = await _ctx(client, "idor-b@example.com")

    r = await client.post(
        f"/families/{unit_a}/cycle-logs",
        json={"member_id": me_b, "logged_on": _day(0), "flow": "medium"},
        headers=_auth(token_a),
    )
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_cycle_delete_rejects_a_foreign_entry(client):
    """IDOR: deleting another unit's cycle entry by id must 404."""
    token_a, unit_a, _me_a = await _ctx(client, "idor-del-a@example.com")
    token_b, unit_b, me_b = await _ctx(client, "idor-del-b@example.com")

    created = await client.post(
        f"/families/{unit_b}/cycle-logs",
        json={"member_id": me_b, "logged_on": _day(0), "flow": "light"},
        headers=_auth(token_b),
    )
    assert created.status_code == 201, created.text
    entry_id = created.json()["id"]

    r = await client.delete(
        f"/families/{unit_a}/cycle-logs/{entry_id}",
        params={"expected_updated_at": created.json()["updated_at"]},
        headers=_auth(token_a),
    )
    assert r.status_code == 404, r.text

    # Still there for its real owner.
    still = (
        await client.get(f"/families/{unit_b}/cycle-logs?member_id={me_b}", headers=_auth(token_b))
    ).json()
    assert len(still) == 1
