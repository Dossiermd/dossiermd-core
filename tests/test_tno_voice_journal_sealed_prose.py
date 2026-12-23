"""Voice journal apply must not destroy or bypass sealed diary prose.

Before the fix a mood-only voice entry rebuilt the day's payload without ``encrypted_text`` (the
sealed prose was lost), and the endpoint had no way to accept sealed text at all, so a client
that sealed a dictated note had it silently dropped.
"""

from __future__ import annotations

import datetime

import pytest

from app.security.envelope import encrypt_journal_prose
from tests.test_tno_account_support import password_era_custody
from tests.test_voice import _auth, _unit

pytestmark = pytest.mark.asyncio


async def _apply(client, token: str, fid: str, action: dict):
    return await client.post(
        f"/families/{fid}/voice-intent/apply-batch",
        json={"actions": [action]},
        headers=_auth(token),
    )


async def _entry(client, token: str, fid: str, me: str) -> dict:
    resp = await client.get(f"/families/{fid}/journal-entries?member_id={me}", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return resp.json()[0]


async def test_voice_journal_keeps_and_accepts_sealed_prose(client, monkeypatch):
    # A password-era family (the shared voice fixtures register one): compat custody.
    password_era_custody(monkeypatch)
    token, fid, me = await _unit(client, "voice-sealed@example.com")
    uid = (await client.get("/me", headers=_auth(token))).json()["id"]
    day = datetime.date.today().isoformat()
    key = bytes([0x94]) * 32
    sealed = encrypt_journal_prose(key, "Morning walk.", author_user_id=uid, entry_date_iso=day)

    put = await client.put(
        f"/families/{fid}/journal-entries",
        json={"member_id": me, "entry_date": day, "encrypted_text": sealed, "tags": ["walk"]},
        headers=_auth(token),
    )
    assert put.status_code == 200, put.text

    # A mood-only voice entry keeps the day's sealed prose and its author.
    resp = await _apply(
        client,
        token,
        fid,
        {"kind": "journal", "member_id": me, "mood": 2, "journal_tags": ["anxious"], "tz": "UTC"},
    )
    assert resp.status_code == 200, resp.text
    entry = await _entry(client, token, fid, me)
    assert entry["encrypted_text"] == sealed
    assert entry["author_user_id"] == uid
    assert entry["text"] == ""
    assert entry["mood"] == 2 and entry["tags"] == ["walk", "anxious"]

    # Spoken plain text cannot be appended to sealed prose: refused, nothing changes.
    resp = await _apply(
        client,
        token,
        fid,
        {"kind": "journal", "member_id": me, "journal_text": "Busy afternoon.", "tz": "UTC"},
    )
    assert resp.status_code == 422, resp.text
    assert (await _entry(client, token, fid, me))["encrypted_text"] == sealed

    # The client seals the merged prose itself and sends it; it replaces the day's sealed text.
    resealed = encrypt_journal_prose(
        key, "Morning walk.\n\nBusy afternoon.", author_user_id=uid, entry_date_iso=day
    )
    resp = await _apply(
        client,
        token,
        fid,
        {
            "kind": "journal",
            "member_id": me,
            "encrypted_text": resealed,
            "journal_expected_updated_at": entry["updated_at"],
            "tz": "UTC",
        },
    )
    assert resp.status_code == 200, resp.text
    entry = await _entry(client, token, fid, me)
    assert entry["encrypted_text"] == resealed
    assert entry["text"] == ""
    assert entry["mood"] == 2  # the earlier mood survives the merge

    # A malformed blob is refused.
    resp = await _apply(
        client,
        token,
        fid,
        {"kind": "journal", "member_id": me, "encrypted_text": "not-a-ciphertext", "tz": "UTC"},
    )
    assert resp.status_code == 422, resp.text
    assert (await _entry(client, token, fid, me))["encrypted_text"] == resealed
