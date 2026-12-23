"""Daily journal: per-day upsert semantics, bounded listing, reminder doneness, and
the privacy invariant (entries never ride the physician report)."""

from __future__ import annotations

import datetime

import pytest

from app import db
from app.services.journal import satisfied_journal_days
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


@pytest.mark.asyncio
async def test_journal_upsert_replaces_the_day(client):
    token, unit_id, self_id = await _ctx(client, "journal@example.com")
    day = datetime.date.today().isoformat()

    r = await client.put(
        f"/families/{unit_id}/journal-entries",
        json={
            "member_id": self_id,
            "entry_date": day,
            "text": "First draft.",
            "mood": 3,
            "tags": [" headache ", "", "travel"],
        },
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["tags"] == ["headache", "travel"]  # trimmed, empties dropped

    # Saving the same day again REPLACES the entry (one per person per day).
    r = await client.put(
        f"/families/{unit_id}/journal-entries",
        json={
            "member_id": self_id,
            "entry_date": day,
            "text": "Second thoughts — better evening.",
            "mood": 4,
            "tags": [],
            "expected_updated_at": first["updated_at"],
        },
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["id"] == first["id"]

    listed = (
        await client.get(
            f"/families/{unit_id}/journal-entries",
            params={"member_id": self_id},
            headers=_auth(token),
        )
    ).json()
    assert len(listed) == 1
    assert listed[0]["text"].startswith("Second thoughts")
    assert listed[0]["mood"] == 4

    # Delete removes the day.
    r = await client.delete(
        f"/families/{unit_id}/journal-entries/{first['id']}",
        params={"expected_updated_at": listed[0]["updated_at"]},
        headers=_auth(token),
    )
    assert r.status_code == 204
    listed = (
        await client.get(
            f"/families/{unit_id}/journal-entries",
            params={"member_id": self_id},
            headers=_auth(token),
        )
    ).json()
    assert listed == []


@pytest.mark.asyncio
async def test_journal_condition_links_are_validated(client):
    """Entries can link the member's OWN condition records; foreign/other-member ids are
    silently dropped, and the association only ever lives inside the encrypted payload."""
    token, unit_id, self_id = await _ctx(client, "journal-cond@example.com")
    # A condition for the self member, and a condition for a *different* managed member.
    my_cond = (
        await client.post(
            f"/families/{unit_id}/records",
            json={"member_id": self_id, "record_type": "condition", "title": "Migraine"},
            headers=_auth(token),
        )
    ).json()["id"]
    other = (
        await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": "Kiddo"},
            headers=_auth(token),
        )
    ).json()["id"]
    other_cond = (
        await client.post(
            f"/families/{unit_id}/records",
            json={"member_id": other, "record_type": "condition", "title": "Eczema"},
            headers=_auth(token),
        )
    ).json()["id"]
    import uuid as _uuid

    r = await client.put(
        f"/families/{unit_id}/journal-entries",
        json={
            "member_id": self_id,
            "entry_date": datetime.date.today().isoformat(),
            "text": "Bad head day.",
            "mood": 2,
            "tags": [],
            # valid own condition + another member's condition + a random uuid
            "record_ids": [my_cond, other_cond, str(_uuid.uuid4())],
        },
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    # Only the member's own condition survives — no IDOR / cross-member linkage.
    assert r.json()["record_ids"] == [my_cond]


@pytest.mark.asyncio
async def test_journal_allows_mood_only_but_rejects_empty(client):
    """A mood-only / tag-only entry is valid (Daylio-style quick log); a wholly-empty
    entry (no text, mood, tags, or conditions) is rejected."""
    token, unit_id, self_id = await _ctx(client, "journal-empty@example.com")
    day = datetime.date.today().isoformat()

    # Mood only, no text — allowed.
    ok = await client.put(
        f"/families/{unit_id}/journal-entries",
        json={"member_id": self_id, "entry_date": day, "text": "", "mood": 5, "tags": []},
        headers=_auth(token),
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["mood"] == 5 and ok.json()["text"] == ""

    # Nothing at all — rejected.
    empty = await client.put(
        f"/families/{unit_id}/journal-entries",
        json={"member_id": self_id, "entry_date": day, "text": "", "mood": None, "tags": []},
        headers=_auth(token),
    )
    assert empty.status_code == 422, empty.text


@pytest.mark.asyncio
async def test_journal_never_rides_the_report(client):
    """Journal entries are private diaries — no report section exists and the text
    must never appear anywhere in a report payload."""
    token, unit_id, self_id = await _ctx(client, "journal-report@example.com")
    await client.put(
        f"/families/{unit_id}/journal-entries",
        json={
            "member_id": self_id,
            "entry_date": datetime.date.today().isoformat(),
            "text": "SENSITIVE-JOURNAL-TEXT",
            "mood": 1,
            "tags": ["SENSITIVE-TAG"],
        },
        headers=_auth(token),
    )
    r = await client.get(f"/families/{unit_id}/members/{self_id}/report", headers=_auth(token))
    assert r.status_code == 200, r.text
    assert "SENSITIVE-JOURNAL-TEXT" not in r.text
    assert "SENSITIVE-TAG" not in r.text
    assert "journal" not in r.json()["sections"]


@pytest.mark.asyncio
async def test_satisfied_journal_days_marks_written_days(client):
    """The 'write your journal' reminder's per-day doneness comes from entries
    (decoupled self-log model, like sleep)."""
    token, unit_id, self_id = await _ctx(client, "journal-remind@example.com")
    today = datetime.date.today()
    yesterday = today - datetime.timedelta(days=1)
    await client.put(
        f"/families/{unit_id}/journal-entries",
        json={
            "member_id": self_id,
            "entry_date": today.isoformat(),
            "text": "Done today.",
            "mood": None,
            "tags": [],
        },
        headers=_auth(token),
    )
    import uuid as _uuid

    mid = _uuid.UUID(self_id)
    async with db.SessionLocal() as session:
        satisfied = await satisfied_journal_days(session, {(mid, today), (mid, yesterday)})
    assert satisfied == {(mid, today)}


@pytest.mark.asyncio
async def test_concurrent_same_day_saves_conflict_instead_of_500(client, monkeypatch):
    """Two devices saving the same day must not race into an IntegrityError.

    ``upsert_journal_entry`` is read-then-insert against a hard UNIQUE(member_id, entry_date),
    so there is a window where both transactions see "no row" and both INSERT. We reproduce
    exactly that window by making the lookup miss once, and require the save that lost to be
    refused as a conflict rather than 500 or replace the winner.
    """
    import app.services.journal as journal_svc

    token, unit_id, self_id = await _ctx(client, "journal-race@example.com")
    day = datetime.date.today().isoformat()
    first = await client.put(
        f"/families/{unit_id}/journal-entries",
        json={"member_id": self_id, "entry_date": day, "text": "first"},
        headers=_auth(token),
    )
    assert first.status_code == 200, first.text

    real = journal_svc._select_entry
    calls = {"n": 0}

    async def blind_once(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return None  # the racing transaction hasn't seen the committed row yet
        return await real(*args, **kwargs)

    monkeypatch.setattr(journal_svc, "_select_entry", blind_once)

    second = await client.put(
        f"/families/{unit_id}/journal-entries",
        json={"member_id": self_id, "entry_date": day, "text": "second"},
        headers=_auth(token),
    )
    assert second.status_code == 409, second.text
    assert second.json()["detail"]["code"] == "journal_entry_conflict"

    listed = (
        await client.get(
            f"/families/{unit_id}/journal-entries?member_id={self_id}", headers=_auth(token)
        )
    ).json()
    assert len(listed) == 1, "the day must still hold exactly one entry"
    assert listed[0]["text"] == "first"


async def _seed_days(client, token, unit_id, member_id, n: int):
    """n consecutive days of entries, oldest first."""
    today = datetime.date.today()
    for i in range(n):
        day = (today - datetime.timedelta(days=i)).isoformat()
        r = await client.put(
            f"/families/{unit_id}/journal-entries",
            json={"member_id": member_id, "entry_date": day, "text": f"day-{i}"},
            headers=_auth(token),
        )
        assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_journal_listing_is_paged_by_limit_and_before_cursor(client):
    """A decade of daily entries must not come back in one unbounded decrypt.

    Every peer domain is bounded (sleep takes `limit`,
    records default to 2000, measurements to 90 days); journal was the outlier.
    """
    token, unit_id, self_id = await _ctx(client, "journal-page@example.com")
    await _seed_days(client, token, unit_id, self_id, 5)

    first = await client.get(
        f"/families/{unit_id}/journal-entries?member_id={self_id}&limit=2", headers=_auth(token)
    )
    assert first.status_code == 200, first.text
    page1 = first.json()
    assert len(page1) == 2, "limit must bound the page"
    assert page1[0]["entry_date"] > page1[1]["entry_date"], "newest first"

    # `before` walks strictly older than the oldest row we already hold — no overlap, no gap.
    second = await client.get(
        f"/families/{unit_id}/journal-entries?member_id={self_id}&limit=2"
        f"&before={page1[-1]['entry_date']}",
        headers=_auth(token),
    )
    assert second.status_code == 200, second.text
    page2 = second.json()
    assert len(page2) == 2
    assert page2[0]["entry_date"] < page1[-1]["entry_date"]
    assert {e["id"] for e in page1}.isdisjoint({e["id"] for e in page2})


@pytest.mark.asyncio
async def test_journal_listing_refuses_an_absurd_span(client):
    """An explicit `start` used to disable the only bound — `start=1900-01-01` selected and
    decrypted every row the person had ever written. A span past the cap is now a 422."""
    token, unit_id, self_id = await _ctx(client, "journal-span@example.com")
    resp = await client.get(
        f"/families/{unit_id}/journal-entries?member_id={self_id}&start=1900-01-01",
        headers=_auth(token),
    )
    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_journal_listing_still_defaults_to_ninety_days(client):
    """The default window is unchanged — pagination must not alter the no-args behaviour."""
    token, unit_id, self_id = await _ctx(client, "journal-default@example.com")
    today = datetime.date.today()
    for day in (today, today - datetime.timedelta(days=200)):
        r = await client.put(
            f"/families/{unit_id}/journal-entries",
            json={"member_id": self_id, "entry_date": day.isoformat(), "text": "x"},
            headers=_auth(token),
        )
        assert r.status_code == 200, r.text

    listed = (
        await client.get(
            f"/families/{unit_id}/journal-entries?member_id={self_id}", headers=_auth(token)
        )
    ).json()
    assert len(listed) == 1, "the 200-day-old entry is outside the default 90-day window"
