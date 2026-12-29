"""The voice journal on a ``tno_v3`` family.

``tests/test_tno_voice_journal_sealed_prose.py`` covers only compat custody. Here the family is a
zero-standing-key one: a voice entry needs the request's grant, keeps the day's sealed prose,
and without keys is refused rather than written keyless.
"""

from __future__ import annotations

import datetime

import pytest
from sqlalchemy import select

import app.db as _appdb
from app.models.family import FamilyMember
from app.security.envelope import encrypt_journal_prose
from tests.test_tno_blind_ingest_and_backup import _bundle
from tests.test_tno_journal_v4 import _grant_headers
from tests.test_tno_opaque_auth import _opaque_login_helper, _opaque_register_helper

pytestmark = pytest.mark.asyncio

PASSWORD = "Voice-Journal-Tno-Pass-1!"  # noqa: S105 - a test credential


async def _owner(client, email):
    reg = await _opaque_register_helper(client, email=email, password=PASSWORD)
    fid, uid = reg["family_id"], reg["user_id"]
    code, login_out, _muk = await _opaque_login_helper(client, email=email, password=PASSWORD)
    assert code == 200
    async with _appdb.SessionLocal() as s:
        me = await s.scalar(
            select(FamilyMember.id).where(
                FamilyMember.family_id == fid, FamilyMember.user_id == uid
            )
        )
    return reg, login_out["access_token"], fid, uid, me


async def test_tno_voice_journal_keeps_sealed_prose_and_needs_keys(client):
    reg, token, fid, uid, me = await _owner(client, "voice-tno@example.com")
    day = datetime.date.today().isoformat()
    sealed = encrypt_journal_prose(
        b"\x94" * 32, "Morning walk.", author_user_id=uid, entry_date_iso=day, place=(fid, me)
    )

    put_path = f"/families/{fid}/journal-entries"
    put = await client.put(
        put_path,
        headers=_grant_headers(token, "PUT", put_path, _bundle(reg)),
        json={"member_id": str(me), "entry_date": day, "encrypted_text": sealed, "tags": ["walk"]},
    )
    assert put.status_code == 200, put.text

    apply_path = f"/families/{fid}/voice-intent/apply-batch"
    action = {
        "kind": "journal",
        "member_id": str(me),
        "mood": 2,
        "journal_tags": ["anxious"],
        "tz": "UTC",
    }
    # No keys: refused, never a keyless write that rebuilds the day's payload.
    bare = await client.post(
        apply_path, headers={"Authorization": f"Bearer {token}"}, json={"actions": [action]}
    )
    assert bare.status_code == 428, bare.text

    resp = await client.post(
        apply_path,
        headers=_grant_headers(token, "POST", apply_path, _bundle(reg)),
        json={"actions": [action]},
    )
    assert resp.status_code == 200, resp.text

    get_path = f"/families/{fid}/journal-entries"
    got = await client.get(
        f"{get_path}?member_id={me}",
        headers=_grant_headers(token, "GET", get_path, _bundle(reg)),
    )
    assert got.status_code == 200, got.text
    entry = got.json()[0]
    assert entry["encrypted_text"] == sealed
    assert entry["text"] == ""
    assert entry["author_user_id"] == str(uid)
    assert entry["mood"] == 2 and entry["tags"] == ["walk", "anxious"]


async def test_tno_cycle_day_saves_answer_with_a_revision_the_next_save_can_name(client):
    """Opening a zero-knowledge family's cipher flushes, so a revision stamped before the payload
    was replaced by the column default and could not be read back for the answer."""
    reg, token, fid, _uid, me = await _owner(client, "revision-tno@example.com")
    day = datetime.date.today().isoformat()
    path = f"/families/{fid}/cycle-logs"
    revision = None
    for flow in ("light", "medium"):
        saved = await client.post(
            path,
            headers=_grant_headers(token, "POST", path, _bundle(reg)),
            json={
                "member_id": str(me),
                "logged_on": day,
                "flow": flow,
                "expected_updated_at": revision,
            },
        )
        assert saved.status_code == 201, saved.text
        assert saved.json()["updated_at"] != revision
        revision = saved.json()["updated_at"]
    listed = await client.get(
        f"{path}?member_id={me}", headers=_grant_headers(token, "GET", path, _bundle(reg))
    )
    assert listed.json()[0]["updated_at"][:26] == revision[:26]
