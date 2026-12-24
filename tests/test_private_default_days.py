"""New treatment cycles, pregnancies and cycle days follow the family's "Private by default" unless the person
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
        "pregnancy": (
            "POST",
            f"/families/{unit}/pregnancies",
            {"member_id": me, "last_period_date": DAY, "notes": "Test note"},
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
@pytest.mark.parametrize(
    ("path", "explicit"),
    [
        (path, e)
        for path in ("treatment", "pregnancy", "cycle_day", "cycle_patch")
        for e in (None, False, True)
    ]
    # The quick log has no privacy choice.
    + [("intimacy", None)],
)
async def test_a_new_entry_follows_the_family_default(client, default_private, explicit, path):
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


@pytest.mark.security_foundation
async def test_a_pregnancy_can_change_its_privacy_and_its_logs_follow(client):
    h, unit, me = await _family(client, "pregnancy-privacy@example.com", True)
    method, url, body = _request("pregnancy", unit, me)
    saved = (await client.request(method, url, json=body, headers=h)).json()
    assert saved["exclude_from_processing"] is True
    log = await client.post(
        f"/families/{unit}/pregnancy-logs",
        json={
            "pregnancy_id": saved["id"],
            "kind": "kick_session",
            "started_at": f"{DAY}T10:00:00Z",
            "count": 7,
        },
        headers=h,
    )
    assert log.status_code == 201, log.text

    for private in (False, True):
        changed = await client.patch(
            f"{url}/{saved['id']}", json={"exclude_from_processing": private}, headers=h
        )
        assert changed.json() == {**saved, "exclude_from_processing": private}
        assert (await client.get(url, headers=h)).json() == [changed.json()]
        logs = await client.get(
            f"/families/{unit}/pregnancy-logs", params={"pregnancy_id": saved["id"]}, headers=h
        )
        assert [row["count"] for row in logs.json()] == [7]

    # An unrelated edit leaves it alone, and a null is refused.
    edited = await client.patch(f"{url}/{saved['id']}", json={"notes": "later"}, headers=h)
    assert edited.json()["exclude_from_processing"] is True
    refused = await client.patch(
        f"{url}/{saved['id']}", json={"exclude_from_processing": None}, headers=h
    )
    assert refused.status_code == 422
