"""Backend validation of the user-declared locale fields on PATCH /me.

The patient clients render country + timezone as strict searchable pickers (no free text),
but the API validates independently — country against the ISO-3166-1 alpha-2 set and timezone
against the IANA database — so a bad value can never be stored regardless of the client.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.localization import is_valid_timezone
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
            "display_name": "U",
            "family_name": "U",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["access_token"]


@pytest.mark.asyncio
async def test_country_accepts_valid_normalises_case_and_rejects_unknown(client):
    token = await _register(client, "loc-country@example.com")

    # A valid ISO code, lowercase, is normalised to upper and stored.
    r = await client.patch("/me", json={"country": "de"}, headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json()["country"] == "DE"

    # An unknown 2-letter code is rejected.
    r = await client.patch("/me", json={"country": "XX"}, headers=_auth(token))
    assert r.status_code == 422

    # Free text (over 2 chars) is rejected too — no more free-text country.
    r = await client.patch("/me", json={"country": "Germany"}, headers=_auth(token))
    assert r.status_code == 422

    # The rejected writes didn't change the stored value.
    me = (await client.get("/me", headers=_auth(token))).json()
    assert me["country"] == "DE"

    # An empty string clears it.
    r = await client.patch("/me", json={"country": ""}, headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json()["country"] is None


@pytest.mark.asyncio
async def test_timezone_accepts_valid_iana_and_rejects_unknown(client):
    token = await _register(client, "loc-tz@example.com")

    r = await client.patch("/me", json={"timezone": "Europe/London"}, headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json()["timezone"] == "Europe/London"

    # Not a real IANA zone → rejected.
    r = await client.patch("/me", json={"timezone": "Mars/Olympus_Mons"}, headers=_auth(token))
    assert r.status_code == 422

    # A stored value survives a rejected write.
    me = (await client.get("/me", headers=_auth(token))).json()
    assert me["timezone"] == "Europe/London"

    # Legacy/merged tz-database aliases (US/Pacific, Asia/Calcutta) ARE accepted and
    # stored as given: validation runs against the pinned tzdata wheel (deterministic —
    # zoneinfo.available_timezones() varies per host OS), whose set includes aliases.
    # The strict pickers offer curated ids, but the web Settings auto-fill
    # (Intl.resolvedOptions().timeZone) can emit an alias on older browsers, and every
    # client renders aliases fine — so rejecting them would only break that flow.
    for alias in ("US/Pacific", "Asia/Calcutta"):
        r = await client.patch("/me", json={"timezone": alias}, headers=_auth(token))
        assert r.status_code == 200, (alias, r.text)
        assert r.json()["timezone"] == alias

    # Empty string clears it (= device-local).
    r = await client.patch("/me", json={"timezone": ""}, headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json()["timezone"] is None


def test_android_timezone_picker_is_subset_of_accepted_set():
    """Cross-client drift guard (source-grep, like the Tier-2 purge check): every id the
    Android picker (generated Timezones.kt) offers must be accepted by the backend — a
    picker entry the server 422s is exactly the bug class that motivated pinning
    validation to the tzdata wheel (this once caught a stray "localtime" artifact)."""
    kt = (
        Path(__file__).resolve().parent.parent
        / "android/app/src/main/java/com/dossiermd/ui/Timezones.kt"
    )
    if not kt.exists():
        pytest.skip("android sources not present")
    ids = set(re.findall(r'"([A-Za-z0-9_+\-/]+)"', kt.read_text()))
    missing = sorted(tz for tz in ids if not is_valid_timezone(tz))
    assert not missing, f"Android picker offers ids the server rejects: {missing[:10]}"
