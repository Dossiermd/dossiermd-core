"""New treatment cycles and cycle days follow the family's "Private by default" unless the person
chose, and a saved day keeps its own privacy."""

from __future__ import annotations

import datetime

import pytest

from tests.test_cycle import _auth, _ctx

DAY = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()


async def _family(client, email: str, default_private: bool):
    token, unit, me = await _ctx(client, email)
    changed = await client.patch(
        f"/units/{unit}", json={"default_private": default_private}, headers=_auth(token)
    )
    assert changed.status_code == 200, changed.text
    return _auth(token), unit, me


def _request(path: str, unit: str, me: str) -> tuple[str, str, dict]:
    day = {"member_id": me, "logged_on": DAY}
    return {
        "treatment": (
            "POST",
            f"/families/{unit}/treatment-cycles",
            {
                "member_id": me,
                "started_on": DAY,
                "cycle_length_days": 21,
                "regimen": "Test regimen",
            },
        ),
        "cycle_day": ("POST", f"/families/{unit}/cycle-logs", {**day, "flow": "light"}),
        "cycle_patch": ("PATCH", f"/families/{unit}/cycle-logs", {**day, "flow": "light"}),
        "intimacy": (
            "POST",
            f"/families/{unit}/intimacy-log",
            {**day, "sexual_activity": "protected"},
        ),
    }[path]


@pytest.mark.security_foundation
@pytest.mark.parametrize("default_private", [False, True])
@pytest.mark.parametrize("explicit", [None, False, True])
@pytest.mark.parametrize("path", ["treatment", "cycle_day", "cycle_patch", "intimacy"])
async def test_a_new_entry_follows_the_family_default(client, default_private, explicit, path):
    if path == "intimacy" and explicit is not None:
        pytest.skip("the quick log has no privacy choice")
    h, unit, me = await _family(client, "default-days@example.com", default_private)
    if path == "treatment":
        from tests.test_schedule import _enable_treatments_for_family

        await _enable_treatments_for_family(unit)
    method, url, body = _request(path, unit, me)
    if explicit is not None:
        body["exclude_from_processing"] = explicit
    saved = await client.request(method, url, json=body, headers=h)
    assert saved.status_code in (200, 201), saved.text
    expected = default_private if explicit is None else explicit
    assert saved.json()["exclude_from_processing"] is expected


@pytest.mark.security_foundation
@pytest.mark.parametrize("private", [False, True])
async def test_a_saved_day_keeps_its_own_privacy(client, private):
    h, unit, me = await _family(client, "saved-days@example.com", not private)
    day = {"member_id": me, "logged_on": DAY}
    url = f"/families/{unit}/cycle-logs"
    first = await client.post(
        url, json={**day, "flow": "light", "exclude_from_processing": private}, headers=h
    )
    assert first.status_code == 201, first.text

    quick = await client.post(
        f"/families/{unit}/intimacy-log", json={**day, "sexual_activity": "protected"}, headers=h
    )
    patched = await client.patch(url, json={**day, "notes": "later"}, headers=h)
    replaced = await client.post(
        url,
        json={**day, "flow": "heavy", "expected_updated_at": patched.json()["updated_at"]},
        headers=h,
    )
    assert replaced.status_code == 201, replaced.text
    for answer in (quick, patched, replaced):
        assert answer.json()["exclude_from_processing"] is private
