"""Cycle hardening: no future-dated days, and partial updates that don't wipe the day.

The POST upsert is a whole-day replace (`_serialise` writes exactly `PAYLOAD_FIELDS`, so an
omitted key lands as null). These pin the guards that keep three clients from corrupting a
history: a future-dated flow entry would forge a phantom period start, and a partial writer
using POST would silently drop everything it didn't send.
"""

from __future__ import annotations

import datetime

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


async def test_future_dated_log_rejected(client):
    """A cycle day cannot be logged in the future — the server is the one guard all three
    clients share."""
    token, unit, me = await _ctx(client, "future@example.com")
    h = _auth(token)

    r = await client.post(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": _day(2), "flow": "medium"},
        headers=h,
    )
    assert r.status_code == 422, r.text

    # Today is still fine — the boundary is inclusive.
    ok = await client.post(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": _day(0), "flow": "medium"},
        headers=h,
    )
    assert ok.status_code == 201, ok.text


async def test_tomorrow_allowed_as_timezone_grace(client):
    """The guard compares against the SERVER's date, but a user in UTC+13 is legitimately a
    calendar day ahead of it. One day of slack keeps them able to log their own today; two days
    is not a timezone, it's a mistake."""
    token, unit, me = await _ctx(client, "tzgrace@example.com")
    r = await client.post(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": _day(1), "flow": "light"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text


async def test_future_dated_intimacy_log_rejected(client):
    """The standalone intimacy log shares the no-future-dates rule."""
    token, unit, me = await _ctx(client, "futureintimacy@example.com")
    r = await client.post(
        f"/families/{unit}/intimacy-log",
        json={"member_id": me, "logged_on": _day(3), "sexual_activity": "protected"},
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text


async def test_patch_merges_and_preserves_unsent_fields(client):
    """PATCH updates only what it sends; everything else on the day survives."""
    token, unit, me = await _ctx(client, "cyclepatch@example.com")
    h = _auth(token)

    await client.post(
        f"/families/{unit}/cycle-logs",
        json={
            "member_id": me,
            "logged_on": _day(0),
            "flow": "heavy",
            "symptoms": ["cramps", "fatigue"],
            "mood": "tired",
            "notes": "rough one",
        },
        headers=h,
    )

    patched = await client.patch(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": _day(0), "bbt": 36.7},
        headers=h,
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["bbt"] == 36.7
    assert body["flow"] == "heavy"
    assert set(body["symptoms"]) == {"cramps", "fatigue"}
    assert body["mood"] == "tired"
    assert body["notes"] == "rough one"

    # Persisted, not merely echoed.
    logs = (await client.get(f"/families/{unit}/cycle-logs?member_id={me}", headers=h)).json()
    day = next(entry for entry in logs if entry["logged_on"] == _day(0))
    assert day["flow"] == "heavy" and day["bbt"] == 36.7


async def test_patch_can_clear_one_field_explicitly(client):
    """An explicit null clears that field alone — "not sent" and "sent as null" differ."""
    token, unit, me = await _ctx(client, "cyclepatchnull@example.com")
    h = _auth(token)
    await client.post(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": _day(0), "flow": "light", "mood": "sad"},
        headers=h,
    )
    r = await client.patch(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": _day(0), "mood": None},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["mood"] is None
    assert r.json()["flow"] == "light"


async def test_patch_missing_day_creates_it(client):
    """PATCHing a day with no entry yet creates one."""
    token, unit, me = await _ctx(client, "cyclepatchnew@example.com")
    r = await client.patch(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": _day(0), "bbt": 36.4},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["bbt"] == 36.4


async def test_patch_rejects_future_dates(client):
    token, unit, me = await _ctx(client, "cyclepatchfuture@example.com")
    r = await client.patch(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": _day(2), "bbt": 36.4},
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text


async def test_suppresses_ovulation_preference_round_trips(client):
    """Hormonal contraception that suppresses ovulation is a USER-DECLARED Tier-0 preference —
    never inferred from a medication name, because inferring contraception use is exactly what
    the reproductive threat model avoids. It pauses the fertile window client-side."""
    token, unit, me = await _ctx(client, "suppress@example.com")
    h = _auth(token)

    before = (
        await client.get(f"/families/{unit}/cycle-preference?member_id={me}", headers=h)
    ).json()
    assert before["suppresses_ovulation"] is False

    put = await client.put(
        f"/families/{unit}/cycle-preference?member_id={me}",
        json={
            "expected_cycle_length": 28,
            "expected_period_length": 4,
            "suppresses_ovulation": True,
        },
        headers=h,
    )
    assert put.status_code == 200, put.text
    assert put.json()["suppresses_ovulation"] is True

    after = (
        await client.get(f"/families/{unit}/cycle-preference?member_id={me}", headers=h)
    ).json()
    assert after["suppresses_ovulation"] is True


async def test_cycle_logs_are_windowed_and_limited(client):
    """The list endpoint no longer decrypts a whole history on every page load. A default
    window covers any realistic chart range; `since` reaches further back explicitly."""
    token, unit, me = await _ctx(client, "cyclewindow@example.com")
    h = _auth(token)
    for offset in (-900, -400, -3):
        await client.post(
            f"/families/{unit}/cycle-logs",
            json={"member_id": me, "logged_on": _day(offset), "flow": "light"},
            headers=h,
        )

    # Default window excludes the very old day but keeps a two-year history.
    default = (await client.get(f"/families/{unit}/cycle-logs?member_id={me}", headers=h)).json()
    days = {row["logged_on"] for row in default}
    assert _day(-3) in days and _day(-400) in days
    assert _day(-900) not in days

    # Explicit `since` reaches back further.
    since = (
        await client.get(
            f"/families/{unit}/cycle-logs?member_id={me}&since={_day(-1000)}", headers=h
        )
    ).json()
    assert _day(-900) in {row["logged_on"] for row in since}

    # `limit` caps the response, newest first.
    capped = (
        await client.get(f"/families/{unit}/cycle-logs?member_id={me}&limit=1", headers=h)
    ).json()
    assert len(capped) == 1
    assert capped[0]["logged_on"] == _day(-3)


async def test_patch_cycle_preference_merges(client):
    """PATCH leaves an unsent preference field untouched; PUT keeps its replace semantics."""
    token, unit, me = await _ctx(client, "prefpatch@example.com")
    h = _auth(token)
    await client.put(
        f"/families/{unit}/cycle-preference?member_id={me}",
        json={"expected_cycle_length": 30, "expected_period_length": 6},
        headers=h,
    )
    r = await client.patch(
        f"/families/{unit}/cycle-preference?member_id={me}",
        json={"expected_cycle_length": 31},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["expected_cycle_length"] == 31
    assert r.json()["expected_period_length"] == 6


async def test_one_day_is_read_however_old_and_saves_under_its_revision(client):
    """The list holds the latest days only (a two-year window, a row limit). A client opens a day
    from before it with `since` = `until` = that day, so it can name the revision it replaces."""
    token, unit, me = await _ctx(client, "cycleoldday@example.com")
    h = _auth(token)
    url = f"/families/{unit}/cycle-logs"
    old = {"member_id": me, "logged_on": _day(-900), "exclude_from_processing": True}
    for body in (
        {**old, "flow": "light", "notes": "years ago"},
        {**old, "logged_on": _day(-901), "flow": "heavy"},
        {**old, "logged_on": _day(-3), "flow": "medium"},
    ):
        assert (await client.post(url, json=body, headers=h)).is_success

    async def read(day: str, extra: str = "") -> list[dict]:
        resp = await client.get(f"{url}?member_id={me}&since={day}&until={day}{extra}", headers=h)
        assert resp.status_code == 200, resp.text
        return resp.json()

    [row] = await read(_day(-900))
    assert (row["logged_on"], row["flow"], row["notes"]) == (_day(-900), "light", "years ago")
    assert row["exclude_from_processing"] is True
    assert await read(_day(-899)) == []

    # Saving without having read the day still replaces nothing.
    edit = {**old, "flow": "spotting", "notes": "corrected"}
    blind = await client.post(url, json={**edit, "expected_updated_at": None}, headers=h)
    assert blind.status_code == 409
    seen = {"expected_updated_at": row["updated_at"]}
    assert (await client.post(url, json={**edit, **seen}, headers=h)).is_success
    [saved] = await read(_day(-900))
    assert (saved["flow"], saved["notes"]) == ("spotting", "corrected")
    assert saved["exclude_from_processing"] is True

    # `until` alone still starts at the default window; it only takes newer days away.
    until = (await client.get(f"{url}?member_id={me}&until={_day(-4)}", headers=h)).json()
    assert until == []

    # Another family's login reads nothing by date either.
    other, _, _ = await _ctx(client, "cycleolddayother@example.com")
    denied = await client.get(
        f"{url}?member_id={me}&since={_day(-900)}&until={_day(-900)}", headers=_auth(other)
    )
    assert denied.status_code in (403, 404)
