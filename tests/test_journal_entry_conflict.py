"""A journal save names the revision it replaces, so a stale one can't erase newer text: an old
offline save or a stale tab is refused with 409 ``journal_entry_conflict``, writes nothing, and
the answer carries no journal content."""

from __future__ import annotations

import datetime
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.exceptions import InvalidTag
from fastapi import HTTPException
from sqlalchemy import update

import app.db as _db
from app.models.journal import JournalEntry
from app.security.envelope import (
    ENVELOPE_V2_1,
    ENVELOPE_V3,
    LockedPrivateEpochError,
    PrivateSlotUnavailableError,
    encrypt_journal_prose,
)
from app.services.unreadable_day import unreadable_reason
from tests.key_change_helpers import change_family_keys
from tests.test_journal import _auth, _ctx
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
    seen = {"expected_updated_at": saved["updated_at"]}
    assert (await client.delete(url, params=seen, headers=h)).status_code == 204
    late = await _save(client, unit, h, me, "Late", expected_updated_at=saved["updated_at"])
    assert late.status_code == 409, late.text
    assert await _texts(client, unit, h, me) == []


@pytest.mark.asyncio
async def test_a_delete_removes_only_the_version_it_names(client):
    token, unit, me = await _ctx(client, "journal-delete-stale@example.com")
    h = _auth(token)
    first = (await _save(client, unit, h, me, "Morning")).json()
    seen = first["updated_at"]
    newer = await _save(client, unit, h, me, "From the laptop", expected_updated_at=seen)
    url = f"/families/{unit}/journal-entries/{first['id']}"

    assert (await client.delete(url, headers=h)).status_code == 422
    stale = await client.delete(url, params={"expected_updated_at": seen}, headers=h)
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "journal_entry_conflict"
    assert "laptop" not in stale.text
    assert await _texts(client, unit, h, me) == ["From the laptop"]

    now = {"expected_updated_at": newer.json()["updated_at"]}
    assert (await client.delete(url, params=now, headers=h)).status_code == 204
    # Its answer was lost: the same delete again says the entry is already gone.
    assert (await client.delete(url, params=now, headers=h)).status_code == 404


@pytest.mark.asyncio
async def test_a_save_between_the_first_look_and_the_lock_stops_the_delete(client, monkeypatch):
    import app.services.journal as journal

    token, unit, me = await _ctx(client, "journal-delete-race@example.com")
    h = _auth(token)
    saved = (await _save(client, unit, h, me, "Morning")).json()
    lock = journal.acquire_family_crypto_lock

    async def saved_meanwhile(session, family_id, **kw):
        held = await lock(session, family_id, **kw)
        await session.execute(
            update(JournalEntry)
            .where(JournalEntry.id == uuid.UUID(saved["id"]))
            .values(updated_at=datetime.datetime.now(tz=datetime.UTC))
            .execution_options(synchronize_session=False)
        )
        return held

    monkeypatch.setattr(journal, "acquire_family_crypto_lock", saved_meanwhile)
    late = await client.delete(
        f"/families/{unit}/journal-entries/{saved['id']}",
        params={"expected_updated_at": saved["updated_at"]},
        headers=h,
    )
    assert late.status_code == 409, late.text


async def _rewrite(entry_id: str, change) -> None:
    async with _db.SessionLocal() as s:
        row = await s.get(JournalEntry, uuid.UUID(entry_id))
        assert row is not None
        await s.execute(
            update(JournalEntry)
            .where(JournalEntry.id == row.id)
            .values(payload_ciphertext=change(row.payload_ciphertext), updated_at=row.updated_at)
        )
        await s.commit()


def _damage(blob: bytes) -> bytes:
    return blob[:-1] + bytes([blob[-1] ^ 1])


async def _list(client, unit, h, me):
    url = f"/families/{unit}/journal-entries?member_id={me}"
    listed = await client.get(url, headers=h)
    assert listed.status_code == 200, listed.text
    return listed.json()


@pytest.mark.asyncio
async def test_a_damaged_day_is_listed_and_replaced_only_on_purpose(client):
    token, unit, me = await _ctx(client, "journal-damaged@example.com")
    h = _auth(token)
    saved = (await _save(client, unit, h, me, "Lost words", mood=4)).json()
    await _rewrite(saved["id"], _damage)

    (day,) = await _list(client, unit, h, me)
    assert day["unreadable"] == "damaged"
    assert (day["text"], day["mood"], day["tags"]) == ("", None, [])
    seen = day["updated_at"]
    assert seen is not None

    # Naming the version is not enough: the writer must say it means to replace what it can't see.
    blind = await _save(client, unit, h, me, "New", expected_updated_at=seen)
    assert blind.status_code == 409, blind.text
    assert blind.json()["detail"]["code"] == "journal_entry_unreadable"
    stale = await _save(client, unit, h, me, "New", replace_unreadable=True)
    assert stale.json()["detail"]["code"] == "journal_entry_conflict"

    done = await _save(
        client, unit, h, me, "New", expected_updated_at=seen, replace_unreadable=True
    )
    assert done.status_code == 200, done.text
    (day,) = await _list(client, unit, h, me)
    assert (day["text"], day["unreadable"]) == ("New", None)


@pytest.mark.asyncio
async def test_a_day_that_opens_after_all_is_not_replaced_as_unreadable(client):
    token, unit, me = await _ctx(client, "journal-opens@example.com")
    h = _auth(token)
    saved = (await _save(client, unit, h, me, "Still here")).json()
    refused = await _save(
        client,
        unit,
        h,
        me,
        "New",
        expected_updated_at=saved["updated_at"],
        replace_unreadable=True,
    )
    assert refused.status_code == 409, refused.text
    assert await _texts(client, unit, h, me) == ["Still here"]


@pytest.mark.asyncio
async def test_a_damaged_day_can_be_deleted(client):
    token, unit, me = await _ctx(client, "journal-damaged-delete@example.com")
    h = _auth(token)
    saved = (await _save(client, unit, h, me, "Lost words")).json()
    await _rewrite(saved["id"], _damage)
    gone = await client.delete(
        f"/families/{unit}/journal-entries/{saved['id']}",
        params={"expected_updated_at": saved["updated_at"]},
        headers=h,
    )
    assert gone.status_code == 204, gone.text


@pytest.mark.asyncio
async def test_a_dictated_mood_never_replaces_a_damaged_day(client):
    token, unit, me = await _ctx(client, "journal-damaged-voice@example.com")
    h = _auth(token)
    saved = (await _save(client, unit, h, me, "Lost words")).json()
    await _rewrite(saved["id"], _damage)
    action = {
        "kind": "journal",
        "member_id": me,
        "tz": "UTC",
        "mood": 3,
        "occurred_at": f"{DAY}T00:00:00Z",
    }
    refused = await client.post(
        f"/families/{unit}/voice-intent/apply-batch", json={"actions": [action]}, headers=h
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "journal_entry_unreadable"
    assert (await _list(client, unit, h, me))[0]["unreadable"] == "damaged"


@pytest.mark.asyncio
async def test_a_locked_day_is_listed_and_never_replaced(client):
    """An entry under an earlier key epoch may open again with that key, so it is not damage."""
    token, unit, me = await _ctx(client, "journal-locked@example.com")
    h = _auth(token)
    saved = (await _save(client, unit, h, me, "Earlier words")).json()
    async with _db.SessionLocal() as session:
        await change_family_keys(session, uuid.UUID(unit))
        await session.commit()
    await _rewrite(saved["id"], lambda _old: bytes([ENVELOPE_V2_1, 2, 0, 1]) + b"\x05" * 60)

    (day,) = await _list(client, unit, h, me)
    assert (day["unreadable"], day["text"]) == ("locked", "")
    refused = await _save(
        client, unit, h, me, "New", expected_updated_at=day["updated_at"], replace_unreadable=True
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "journal_entry_unreadable"


@pytest.mark.parametrize(
    ("exc", "blob", "reason"),
    [
        (InvalidTag(), bytes([ENVELOPE_V2_1, 2, 0, 3]) + b"x" * 40, "damaged"),
        (InvalidTag(), bytes([ENVELOPE_V2_1, 2, 0, 2]) + b"x" * 40, "locked"),
        (InvalidTag(), bytes([2]) + b"x" * 40, "damaged"),
        # Damage in the header names a key that was never made for such an entry.
        (InvalidTag(), bytes([ENVELOPE_V2_1, 2, 0, 4]) + b"x" * 40, "damaged"),
        (InvalidTag(), bytes([ENVELOPE_V2_1, 2, 0, 0]) + b"x" * 40, "damaged"),
        (InvalidTag(), bytes([ENVELOPE_V2_1, 2, 0]), "damaged"),
        (InvalidTag(), bytes([ENVELOPE_V2_1, 1, 0, 2]) + b"x" * 40, "damaged"),
        (InvalidTag(), bytes([ENVELOPE_V2_1 ^ 0x80, 2, 0, 3]) + b"x" * 40, "damaged"),
        (InvalidTag(), b"", "damaged"),
        (InvalidTag(), bytes([ENVELOPE_V3, 1]) + b"x" * 60, "damaged"),
        (ValueError("not an entry"), b"", "damaged"),
        (LockedPrivateEpochError(), bytes([ENVELOPE_V2_1, 2, 0, 2]) + b"x" * 40, "locked"),
        (LockedPrivateEpochError(), bytes([ENVELOPE_V2_1, 2, 0, 4]) + b"x" * 40, "damaged"),
        (PrivateSlotUnavailableError(), b"", "locked"),
        (HTTPException(428), b"", None),
        (RuntimeError(), b"", None),
        (PermissionError(), b"", None),
    ],
)
def test_only_an_entry_no_key_opens_counts_as_damaged(exc, blob, reason):
    cipher = SimpleNamespace(key_epoch=3, strict_versioned=True, has_private_key=True)
    assert unreadable_reason(cipher, blob, exc) == reason
    # Without the private key nobody can tell whether a private entry is damaged.
    cipher.has_private_key = False
    without = "locked" if isinstance(exc, InvalidTag | LockedPrivateEpochError) else reason
    assert unreadable_reason(cipher, blob, exc) == without
    # The standard key at hand is the only one an entry that is not private can be under.
    if isinstance(exc, InvalidTag | LockedPrivateEpochError):
        assert unreadable_reason(cipher, blob, exc, private=False) == "damaged"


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
async def test_a_stale_sealed_voice_note_is_refused_with_its_whole_batch(client):
    """A dictated note on a sealed day replaces the day's prose, so it names the entry it was
    built on. Two notes in one batch both name the version from before the batch."""
    token, unit, me = await _unit(client, "journal-voice-stale@example.com")
    h = _auth(token)
    uid = (await client.get("/me", headers=h)).json()["id"]

    def sealed(text: str) -> str:
        key = bytes([0x94]) * 32
        return encrypt_journal_prose(
            key, text, author_user_id=uid, entry_date_iso=DAY, place=(unit, me)
        )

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
    from app.api.journal import journal_conflict, journal_unreadable

    message = journal_conflict().detail["message"]
    unreadable = journal_unreadable().detail["message"]
    shared = (
        "The entry saved for this day is damaged and can't be opened.",
        "The entry saved for this day is locked with a key that isn't available here, "
        "so it can't be opened or replaced.",
        "Replace the damaged entry?",
        "What it says can't be shown. Replacing it removes it for good.",
        "Replace entry",
    )
    root = Path(__file__).resolve().parents[1]
    for twin in (
        "web/src/lib/journal.ts",
        "android/app/src/main/java/com/dossiermd/ui/JournalDraft.kt",
        "ios/DossierMD/UI/JournalDraft.swift",
    ):
        source = (root / twin).read_text()
        for copy in (message, unreadable, *shared):
            assert f'"{copy}"' in source, (twin, copy)
