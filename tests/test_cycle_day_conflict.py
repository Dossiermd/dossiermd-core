"""A whole-day cycle save names the revision it replaces, so a stale capture can't erase a newer
day (issue #116): an old offline capture or a stale tab is refused with 409
``cycle_day_conflict``, writes nothing, and carries no medical data in the answer."""

from __future__ import annotations

import datetime
import uuid

import pytest

from tests.report_review_cases import enforced_mode  # noqa: F401 — fixture
from tests.test_cycle import _auth, _ctx

pytestmark = pytest.mark.usefixtures("enforced_mode")

DAY = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()


async def _save(client, unit, h, body, key=None):
    headers = dict(h)
    if key:
        headers["Idempotency-Key"] = key
    return await client.post(f"/families/{unit}/cycle-logs", json=body, headers=headers)


async def _day(client, unit, me, h):
    logs = (await client.get(f"/families/{unit}/cycle-logs?member_id={me}", headers=h)).json()
    return next(x for x in logs if x["logged_on"] == DAY)


async def test_a_stale_capture_is_refused_and_writes_nothing(client):
    token, unit, me = await _ctx(client, "conflict-stale@example.com")
    h = _auth(token)
    first = await _save(client, unit, h, {"member_id": me, "logged_on": DAY, "flow": "light"})
    assert first.status_code == 201, first.text
    seen = first.json()["updated_at"]

    # Another device saves the day over the version it read.
    newer = await _save(
        client,
        unit,
        h,
        {
            "member_id": me,
            "logged_on": DAY,
            "flow": "heavy",
            "notes": "from the phone",
            "expected_updated_at": seen,
        },
    )
    assert newer.status_code == 201, newer.text
    assert newer.json()["updated_at"] != seen

    # The old capture, made against the first version, arrives late.
    stale = await _save(
        client,
        unit,
        h,
        {"member_id": me, "logged_on": DAY, "flow": "spotting", "expected_updated_at": seen},
        key=str(uuid.uuid4()),
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "cycle_day_conflict"
    assert "flow" not in stale.text and "phone" not in stale.text

    day = await _day(client, unit, me, h)
    assert day["flow"] == "heavy" and day["notes"] == "from the phone"


async def test_a_write_without_a_revision_creates_but_never_replaces(client):
    token, unit, me = await _ctx(client, "conflict-norev@example.com")
    h = _auth(token)
    created = await _save(client, unit, h, {"member_id": me, "logged_on": DAY, "flow": "medium"})
    assert created.status_code == 201, created.text

    for revision in ({}, {"expected_updated_at": None}):
        again = await _save(
            client, unit, h, {"member_id": me, "logged_on": DAY, "flow": "light", **revision}
        )
        assert again.status_code == 409, again.text
    assert (await _day(client, unit, me, h))["flow"] == "medium"


async def test_a_revision_for_a_day_that_is_gone_is_refused(client):
    token, unit, me = await _ctx(client, "conflict-gone@example.com")
    h = _auth(token)
    created = (
        await _save(client, unit, h, {"member_id": me, "logged_on": DAY, "flow": "light"})
    ).json()
    deleted = await client.delete(
        f"/families/{unit}/cycle-logs/{created['id']}",
        params={"expected_updated_at": created["updated_at"]},
        headers=h,
    )
    assert deleted.status_code == 204
    late = await _save(
        client,
        unit,
        h,
        {
            "member_id": me,
            "logged_on": DAY,
            "flow": "heavy",
            "expected_updated_at": created["updated_at"],
        },
    )
    assert late.status_code == 409, late.text


async def test_a_delete_removes_only_the_version_it_names(client):
    token, unit, me = await _ctx(client, "conflict-delete@example.com")
    h = _auth(token)
    first = (
        await _save(client, unit, h, {"member_id": me, "logged_on": DAY, "flow": "light"})
    ).json()
    newer = await _save(
        client,
        unit,
        h,
        {
            "member_id": me,
            "logged_on": DAY,
            "flow": "heavy",
            "expected_updated_at": first["updated_at"],
        },
    )
    assert newer.status_code == 201, newer.text
    url = f"/families/{unit}/cycle-logs/{first['id']}"
    assert (await client.delete(url, headers=h)).status_code == 422
    stale = await client.delete(url, params={"expected_updated_at": first["updated_at"]}, headers=h)
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "cycle_day_conflict"
    assert (await _day(client, unit, me, h))["flow"] == "heavy"
    seen = {"expected_updated_at": newer.json()["updated_at"]}
    assert (await client.delete(url, params=seen, headers=h)).status_code == 204


async def test_a_replayed_committed_write_is_acknowledged_not_refused(client):
    token, unit, me = await _ctx(client, "conflict-replay@example.com")
    h = _auth(token)
    key = str(uuid.uuid4())
    body = {"member_id": me, "logged_on": DAY, "flow": "light"}
    first = await _save(client, unit, h, body, key=key)
    assert first.status_code == 201, first.text
    # Its answer was lost; the queue resends the same body under the same key. The revision it
    # names (none) no longer matches, but the receipt answers first.
    replay = await _save(client, unit, h, body, key=key)
    assert replay.status_code == 201, replay.text
    assert replay.json()["idempotent_replay"] is True


async def test_patch_checks_a_revision_only_when_sent(client):
    token, unit, me = await _ctx(client, "conflict-patch@example.com")
    h = _auth(token)
    saved = (
        await _save(client, unit, h, {"member_id": me, "logged_on": DAY, "flow": "light"})
    ).json()
    url = f"/families/{unit}/cycle-logs"

    stale = await client.patch(
        url,
        json={"member_id": me, "logged_on": DAY, "mood": "calm", "expected_updated_at": None},
        headers=h,
    )
    assert stale.status_code == 409, stale.text

    checked = await client.patch(
        url,
        json={
            "member_id": me,
            "logged_on": DAY,
            "mood": "calm",
            "expected_updated_at": saved["updated_at"],
        },
        headers=h,
    )
    assert checked.status_code == 200, checked.text
    assert checked.json()["flow"] == "light" and checked.json()["mood"] == "calm"

    # Without a revision the merge only touches what it sends (the intimacy quick-log too).
    unchecked = await client.patch(
        url, json={"member_id": me, "logged_on": DAY, "bbt": 36.6}, headers=h
    )
    assert unchecked.status_code == 200, unchecked.text
    assert unchecked.json()["mood"] == "calm"


def test_the_conflict_copy_is_the_same_on_every_client():
    """The server's message and the three clients' CYCLE_DAY_CONFLICT are one sentence."""
    from pathlib import Path

    from app.api.cycle import _conflict, _private

    message = _conflict().detail["message"]
    deleting = _conflict("deleting").detail["message"]
    private = _private().detail["message"]
    root = Path(__file__).resolve().parents[1]
    for twin in (
        "web/src/lib/cycle.ts",
        "android/app/src/main/java/com/dossiermd/ui/CycleScreen.kt",
        "ios/DossierMD/Screens/CycleScreen.swift",
    ):
        source = (root / twin).read_text()
        assert f'CYCLE_DAY_CONFLICT = "{message}"' in source, twin
        assert f'CYCLE_DAY_DELETE_CONFLICT = "{deleting}"' in source, twin
        assert f'CYCLE_DAY_PRIVATE = "{private}"' in source, twin
