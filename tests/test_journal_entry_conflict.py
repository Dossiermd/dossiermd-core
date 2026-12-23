"""A journal save names the revision it replaces, so a stale one can't erase newer text: an old
offline save or a stale tab is refused with 409 ``journal_entry_conflict``, writes nothing, and
the answer carries no journal content."""

from __future__ import annotations

import datetime
import uuid
from pathlib import Path

import pytest

from app.security.envelope import encrypt_journal_prose
from tests.test_journal import _auth, _ctx
from tests.test_tno_account_support import password_era_custody
from tests.test_voice import _unit

DAY = datetime.date.today().isoformat()


async def _save(client, unit, h, member, text, key=None, **over):
    headers = {**h, "Idempotency-Key": key} if key else h
    return await client.put(
        f"/families/{unit}/journal-entries",
        json={"member_id": member, "entry_date": DAY, "text": text, **over},
        headers=headers,
    )


async def _texts(client, unit, h, member):
    url = f"/families/{unit}/journal-entries?member_id={member}"
    return [e["text"] for e in (await client.get(url, headers=h)).json()]


@pytest.mark.asyncio
async def test_a_stale_save_is_refused_and_writes_nothing(client):
    token, unit, me = await _ctx(client, "journal-stale@example.com")
    h = _auth(token)
    first = await _save(client, unit, h, me, "Morning")
    assert first.status_code == 200, first.text
    seen = first.json()["updated_at"]
    newer = await _save(client, unit, h, me, "From the laptop", expected_updated_at=seen)
    assert newer.status_code == 200, newer.text
    assert newer.json()["updated_at"] != seen

    key = str(uuid.uuid4())
    stale = await _save(client, unit, h, me, "Old", key=key, expected_updated_at=seen)
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "journal_entry_conflict"
    assert "laptop" not in stale.text
    assert await _texts(client, unit, h, me) == ["From the laptop"]

    # The refusal spent no receipt: the reviewed save goes out under the same key.
    kept = await _save(
        client, unit, h, me, "Mine", key=key, expected_updated_at=newer.json()["updated_at"]
    )
    assert kept.status_code == 200 and kept.json()["text"] == "Mine", kept.text


@pytest.mark.asyncio
async def test_a_save_that_saw_no_entry_creates_but_never_replaces(client):
    token, unit, me = await _ctx(client, "journal-norev@example.com")
    h = _auth(token)
    assert (await _save(client, unit, h, me, "Saved")).status_code == 200
    for revision in ({}, {"expected_updated_at": None}):
        again = await _save(client, unit, h, me, "Blind", **revision)
        assert again.status_code == 409, again.text
    assert await _texts(client, unit, h, me) == ["Saved"]


@pytest.mark.asyncio
async def test_a_revision_for_a_deleted_entry_is_refused(client):
    token, unit, me = await _ctx(client, "journal-gone@example.com")
    h = _auth(token)
    saved = (await _save(client, unit, h, me, "Saved")).json()
    url = f"/families/{unit}/journal-entries/{saved['id']}"
    assert (await client.delete(url, headers=h)).status_code == 204
    late = await _save(client, unit, h, me, "Late", expected_updated_at=saved["updated_at"])
    assert late.status_code == 409, late.text
    assert await _texts(client, unit, h, me) == []


@pytest.mark.asyncio
async def test_a_replayed_committed_save_is_acknowledged_not_refused(client):
    token, unit, me = await _ctx(client, "journal-replay@example.com")
    h = _auth(token)
    key = str(uuid.uuid4())
    assert (await _save(client, unit, h, me, "Once", key=key)).status_code == 200
    replay = await _save(client, unit, h, me, "Once", key=key)
    assert replay.status_code == 200, replay.text
    assert replay.json()["idempotent_replay"] is True


@pytest.mark.asyncio
async def test_a_stale_sealed_voice_note_is_refused_with_its_whole_batch(client, monkeypatch):
    """A dictated note on a sealed day replaces the day's prose, so it names the entry it was
    built on. Two notes in one batch both name the version from before the batch."""
    password_era_custody(monkeypatch)
    token, unit, me = await _unit(client, "journal-voice-stale@example.com")
    h = _auth(token)
    uid = (await client.get("/me", headers=h)).json()["id"]

    def sealed(text: str) -> str:
        key = bytes([0x94]) * 32
        return encrypt_journal_prose(key, text, author_user_id=uid, entry_date_iso=DAY)

    async def apply(*notes, revision):
        actions = [
            {
                "kind": "journal",
                "member_id": me,
                "tz": "UTC",
                "encrypted_text": note,
                "occurred_at": f"{DAY}T00:00:00Z",
                "journal_expected_updated_at": revision,
            }
            for note in notes
        ]
        url = f"/families/{unit}/voice-intent/apply-batch"
        return await client.post(url, json={"actions": actions}, headers=h)

    async def stored():
        url = f"/families/{unit}/journal-entries?member_id={me}"
        return (await client.get(url, headers=h)).json()[0]

    first = await _save(client, unit, h, me, "", encrypted_text=sealed("a"))
    seen = first.json()["updated_at"]
    newer = sealed("a, longer")
    await _save(client, unit, h, me, "", encrypted_text=newer, expected_updated_at=seen)

    for revision in (seen, None):
        refused = await apply(sealed("a b"), revision=revision)
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["code"] == "journal_entry_conflict"
    day = await stored()
    assert day["encrypted_text"] == newer

    last = sealed("a, longer b c")
    done = await apply(sealed("a, longer b"), last, revision=day["updated_at"])
    assert done.status_code == 200, done.text
    assert (await stored())["encrypted_text"] == last


def test_the_conflict_copy_is_the_same_on_every_client():
    from app.api.journal import journal_conflict

    message = journal_conflict().detail["message"]
    root = Path(__file__).resolve().parents[1]
    for twin in (
        "web/src/lib/journal.ts",
        "android/app/src/main/java/com/dossiermd/ui/JournalDraft.kt",
        "ios/DossierMD/UI/JournalDraft.swift",
    ):
        assert f'"{message}"' in (root / twin).read_text(), twin
