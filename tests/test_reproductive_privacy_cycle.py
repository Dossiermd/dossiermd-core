"""Menstrual-cycle data gets the same "Keep private" guarantee medications already have.

The reproductive-privacy design promises that anything marked private is filtered from EVERY
egress. That held for `Supplement` and not for `CycleLog`, which carries the more exposing
fields — intercourse, LH tests, cervical mucus. These pin the guarantee end to end:

* the flag round-trips on the API,
* a private day never reaches the physician report or the assistant,
* the intimate fields never leave through either path even for a NON-private day (the
  summarisers emit stats only — true today, but nothing pinned it),
* the cycle section is opt-IN, so an unedited share link doesn't publish period dates,
* the report honours its own date window.
"""

from __future__ import annotations

import datetime
import uuid

import pytest

from app.schemas import DEFAULT_OFF_REPORT_SECTIONS, REPORT_SECTIONS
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
    me = (await client.get("/me", headers=_auth(token))).json()
    unit_id = me["units"][0]["id"]
    user_id = me["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id, user_id


def _day(offset: int) -> str:
    return (datetime.date.today() + datetime.timedelta(days=offset)).isoformat()


async def _log(client, token, unit, me, offset, **fields):
    r = await client.post(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": _day(offset), **fields},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_cycle_exclude_from_processing_round_trips(client):
    """Defaults false, settable at create, survives a re-list, and can be toggled by PATCH."""
    token, unit, me, _ = await _ctx(client, "cycpriv-roundtrip@example.com")

    plain = await _log(client, token, unit, me, -1, flow="medium")
    assert plain["exclude_from_processing"] is False

    priv = await _log(client, token, unit, me, -2, flow="light", exclude_from_processing=True)
    assert priv["exclude_from_processing"] is True

    listed = (
        await client.get(f"/families/{unit}/cycle-logs?member_id={me}", headers=_auth(token))
    ).json()
    assert next(x for x in listed if x["logged_on"] == _day(-2))["exclude_from_processing"] is True

    r = await client.patch(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": _day(-2), "exclude_from_processing": False},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["exclude_from_processing"] is False


@pytest.mark.asyncio
async def test_cycle_section_is_opt_in(client):
    """An unedited share link must not publish menstrual-cycle data. "cycle" is a real section,
    but it is NOT in the safe defaults an omitted selection resolves to."""
    assert "cycle" in REPORT_SECTIONS
    assert "cycle" in DEFAULT_OFF_REPORT_SECTIONS

    token, unit, me, _ = await _ctx(client, "cycpriv-optin@example.com")
    await _log(client, token, unit, me, -3, flow="heavy")

    # No sections given → the safe defaults, without any opt-in section.
    r = await client.get(f"/families/{unit}/members/{me}/report", headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json().get("cycle") is None

    # Asking for it explicitly still works.
    asked = await client.get(
        f"/families/{unit}/members/{me}/report",
        params={"sections": "cycle"},
        headers=_auth(token),
    )
    assert asked.status_code == 200, asked.text
    assert asked.json()["cycle"] is not None
    assert asked.json()["cycle"]["logged_days"] >= 1


@pytest.mark.asyncio
async def test_a_narrowed_section_list_is_honoured_verbatim(client):
    """The server has no second safety net, and that is deliberate — so the clients must be right.

    Omitted sections mean the safe defaults (an EMPTY list is refused) and an explicit
    list is exactly what was asked for. That is the whole opt-in mechanism, and it means
    a client that seeds every checkbox and then sends the ticked subset publishes ``cycle`` the
    moment the user unticks anything else — a NARROWING action that widens the link
    (fixed on Android and web in the same unit of work).

    Pinned here because the shape is easy to reintroduce on a fourth surface, and because the
    server deliberately will not second-guess an explicit request: a clinician link that really
    does need cycle data has to be possible.
    """
    token, unit, me, _ = await _ctx(client, "cycpriv-narrowed@example.com")
    await _log(client, token, unit, me, -3, flow="heavy")

    # Every domain is available here (treatments ships flagged off; an explicitly requested
    # unavailable domain is a 404 since report review, which is not what this test is about).
    from tests.hub_helpers import enable_flag

    await enable_flag("treatments")
    # A narrowed list that does NOT name cycle: nothing leaks, however long the list is.
    narrowed = ",".join(s for s in REPORT_SECTIONS if s not in ("cycle", "nutrition"))
    r = await client.get(
        f"/families/{unit}/members/{me}/report",
        params={"sections": narrowed},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json().get("cycle") is None

    # The same list WITH cycle in it is honoured verbatim — no server-side veto to rely on.
    widened = ",".join(s for s in REPORT_SECTIONS if s != "nutrition")
    r2 = await client.get(
        f"/families/{unit}/members/{me}/report",
        params={"sections": widened},
        headers=_auth(token),
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["cycle"] is not None


@pytest.mark.asyncio
async def test_private_cycle_day_excluded_from_report(client):
    """A day marked private contributes nothing to the clinician summary."""
    token, unit, me, _ = await _ctx(client, "cycpriv-report@example.com")
    await _log(client, token, unit, me, -30, flow="medium", symptoms=["PUBLICSYMPTOM"])
    await _log(
        client,
        token,
        unit,
        me,
        -2,
        flow="heavy",
        symptoms=["SECRETSYMPTOM"],
        exclude_from_processing=True,
    )

    r = await client.get(
        f"/families/{unit}/members/{me}/report",
        params={"sections": "cycle"},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert "SECRETSYMPTOM" not in r.text
    assert "PUBLICSYMPTOM" in r.text
    # The private day is not counted at all.
    assert r.json()["cycle"]["logged_days"] == 1


@pytest.mark.asyncio
async def test_report_never_emits_intimate_cycle_fields(client):
    """Even for a NON-private day, the clinician summary is stats only — intercourse, LH,
    mucus, BBT and the free-text note never leave."""
    token, unit, me, _ = await _ctx(client, "cycpriv-fields@example.com")
    await _log(
        client,
        token,
        unit,
        me,
        -1,
        flow="medium",
        bbt=36.61,
        lh_test="positive",
        cervical_mucus="eggwhite",
        sexual_activity="unprotected",
        notes="SECRETNOTE",
    )

    r = await client.get(
        f"/families/{unit}/members/{me}/report",
        params={"sections": "cycle"},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    body = r.text
    for leak in ("unprotected", "eggwhite", "SECRETNOTE", "36.61", "positive"):
        assert leak not in body, f"{leak!r} leaked into the report"


@pytest.mark.asyncio
async def test_cycle_report_respects_the_window(client):
    """The cycle query honours window_days like its neighbours, instead of reading all history."""
    token, unit, me, _ = await _ctx(client, "cycpriv-window@example.com")
    await _log(client, token, unit, me, -400, flow="medium")
    await _log(client, token, unit, me, -3, flow="medium")

    r = await client.get(
        f"/families/{unit}/members/{me}/report",
        params={"sections": "cycle", "window_days": 30},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["cycle"]["logged_days"] == 1


@pytest.mark.asyncio
async def test_isolated_spotting_does_not_start_a_cycle(client):
    """Ovulation/implantation spotting and breakthrough bleeding are not new periods. A start
    must reach `light`, or be the first day of a run that does — otherwise one spotting day
    forges a cycle, halving the average and flipping regularity to "irregular"."""
    token, unit, me, _ = await _ctx(client, "cycspot@example.com")
    for offset in range(-60, -55):
        await _log(client, token, unit, me, offset, flow="medium")
    await _log(client, token, unit, me, -45, flow="spotting")  # isolated, mid-cycle
    for offset in range(-32, -27):
        await _log(client, token, unit, me, offset, flow="medium")

    r = await client.get(
        f"/families/{unit}/members/{me}/report",
        params={"sections": "cycle"},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    starts = r.json()["cycle"]["recent_period_starts"]
    assert starts == [_day(-60), _day(-32)], starts
    assert r.json()["cycle"]["avg_cycle_length"] == 28


@pytest.mark.asyncio
async def test_spotting_that_opens_a_real_period_still_counts_as_the_start(client):
    """The common case — a day of spotting then a real flow — starts on the spotting day."""
    token, unit, me, _ = await _ctx(client, "cycspotopen@example.com")
    await _log(client, token, unit, me, -30, flow="spotting")
    for offset in range(-29, -26):
        await _log(client, token, unit, me, offset, flow="medium")

    r = await client.get(
        f"/families/{unit}/members/{me}/report",
        params={"sections": "cycle"},
        headers=_auth(token),
    )
    assert r.json()["cycle"]["recent_period_starts"] == [_day(-30)]


@pytest.mark.asyncio
async def test_private_cycle_day_excluded_from_assistant_context(client):
    """The assistant's structured snapshot skips private days and never carries the intimate
    fields — the guarantee `gather_structured_context` already gives medications."""
    token, unit, me, user_id = await _ctx(client, "cycpriv-assistant@example.com")
    await _log(client, token, unit, me, -30, flow="medium", symptoms=["PUBLICSYMPTOM"])
    await _log(
        client,
        token,
        unit,
        me,
        -2,
        flow="heavy",
        symptoms=["SECRETSYMPTOM"],
        sexual_activity="unprotected",
        notes="SECRETNOTE",
        exclude_from_processing=True,
    )

    from app.db import SessionLocal
    from app.rag.structured import gather_structured_context
    from app.security.principal import Principal

    async with SessionLocal() as session:
        snaps = await gather_structured_context(
            session,
            uuid.UUID(unit),
            Principal.user(user_id),
            user_id=uuid.UUID(user_id),
            member_id=uuid.UUID(me),
        )
    blob = "\n".join(c.text for c in snaps)
    assert "SECRETSYMPTOM" not in blob
    assert "SECRETNOTE" not in blob
    assert "unprotected" not in blob
    assert "PUBLICSYMPTOM" in blob
