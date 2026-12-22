"""Scaling-infrastructure regressions: recovery-phrase reissue, the shared SSE
pub/sub subscriber, and the async (off-loop) Argon2id auth path.

- Reissue: POST /units/{id}/recovery-phrase rotates the recovery wrap of the family
  DEK — the new phrase unwraps it, the old one no longer does, and the rotation is
  audited. Password re-auth gates it.
- RealtimeSubscriber (app/realtime.py): ONE pub/sub connection per process,
  demultiplexed to per-stream queues — exercised here with a fake pubsub (no Redis).
- Auth still works end-to-end after every Argon2id call moved to asyncio.to_thread.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import select

from app import db
from app.models.audit import AuditAction, AuditLog
from app.models.family_key import FamilyKey
from app.realtime import RealtimeSubscriber
from app.security import recovery
from tests.account_acceptance import valid_acceptance

PASSWORD = "correct horse battery staple"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PASSWORD,
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# --- Recovery-phrase reissue -------------------------------------------------------


@pytest.mark.asyncio
async def test_recovery_reissue_rotates_the_wrap_and_invalidates_the_old_phrase(client):
    body = await _register(client, "reissue@example.com")
    token, old_phrase = body["access_token"], body["recovery_code"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]

    resp = await client.post(
        f"/units/{unit_id}/recovery-phrase", json={"password": PASSWORD}, headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text
    new_phrase = resp.json()["recovery_phrase"]
    assert new_phrase != old_phrase
    assert len(new_phrase.split()) == 24  # a fresh BIP39 mnemonic (256-bit)
    assert recovery.is_valid_recovery_code(new_phrase)

    fam = uuid.UUID(unit_id)
    async with db.SessionLocal() as s:
        row = (await s.execute(select(FamilyKey).where(FamilyKey.family_id == fam))).scalar_one()
        # The NEW phrase unwraps the stored recovery wrap (restore path stays whole)…
        dek = recovery.unwrap_dek(row.recovery_wrapped_dek, new_phrase, row.recovery_salt, fam)
        assert len(dek) == 32
        # …and the OLD phrase no longer restores anything.
        with pytest.raises(InvalidTag):
            recovery.unwrap_dek(row.recovery_wrapped_dek, old_phrase, row.recovery_salt, fam)
        # The rotation is audited as a key event.
        audits = (
            (
                await s.execute(
                    select(AuditLog).where(
                        AuditLog.family_id == fam,
                        AuditLog.action == AuditAction.key_rewrap_recovery,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert audits and all(a.reason == "Action recorded." for a in audits)


@pytest.mark.asyncio
async def test_recovery_reissue_requires_the_current_password(client):
    body = await _register(client, "reissue-wrongpw@example.com")
    token, old_phrase = body["access_token"], body["recovery_code"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]

    resp = await client.post(
        f"/units/{unit_id}/recovery-phrase",
        json={"password": "not the right password"},
        headers=_auth(token),
    )
    assert resp.status_code == 400
    # The stored wrap is untouched — the old phrase still works.
    fam = uuid.UUID(unit_id)
    async with db.SessionLocal() as s:
        row = (await s.execute(select(FamilyKey).where(FamilyKey.family_id == fam))).scalar_one()
        assert (
            len(recovery.unwrap_dek(row.recovery_wrapped_dek, old_phrase, row.recovery_salt, fam))
            == 32
        )


@pytest.mark.asyncio
async def test_recovery_phrase_verify(client):
    """The redemption path: a user can confirm their saved phrase unwraps the key (read-only).
    Correct → valid; a well-formed-but-wrong phrase → invalid+well_formed; garbage → not
    well_formed. Verifying never mutates the stored wrap."""
    body = await _register(client, "verify@example.com")
    token, phrase = body["access_token"], body["recovery_code"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    url = f"/units/{unit_id}/recovery-phrase/verify"

    ok = await client.post(url, json={"phrase": phrase}, headers=_auth(token))
    assert ok.status_code == 200, ok.text
    assert ok.json() == {"valid": True, "well_formed": True}

    # A different valid BIP39 phrase is well-formed but doesn't unwrap this key.
    other = recovery.generate_recovery_code()
    wrong = await client.post(url, json={"phrase": other}, headers=_auth(token))
    assert wrong.json() == {"valid": False, "well_formed": True}

    # Gibberish fails the BIP39 checksum.
    bad = await client.post(url, json={"phrase": "not a real phrase at all"}, headers=_auth(token))
    assert bad.json() == {"valid": False, "well_formed": False}

    # The correct phrase STILL works afterwards — verifying changed nothing.
    again = await client.post(url, json={"phrase": phrase}, headers=_auth(token))
    assert again.json()["valid"] is True

    # A legacy family serves no wrap: its phrase is checked here, not on the device.
    wrap = await client.get(f"/units/{unit_id}/recovery-phrase/wrap", headers=_auth(token))
    assert wrap.status_code == 200, wrap.text
    assert wrap.json() == {"recovery_wrapped": None, "pub_vault": None}


# --- Shared realtime subscriber (fake pubsub, no Redis) ----------------------------


class FakePubSub:
    """Plays back a shared script of pub/sub messages (or exceptions to raise)."""

    def __init__(self, script: list) -> None:
        self.script = script
        self.patterns: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def psubscribe(self, *patterns: str) -> None:
        self.patterns.extend(patterns)

    async def get_message(self, ignore_subscribe_messages=True, timeout=None):
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        await asyncio.sleep(0.005)
        return None


class FakeRedis:
    def __init__(self, script: list) -> None:
        self.script = script

    def pubsub(self) -> FakePubSub:
        return FakePubSub(self.script)


def _msg(channel: str, data: str) -> dict:
    # Shape matches redis-py's pmessage dicts (bytes on the wire).
    return {
        "type": "pmessage",
        "pattern": b"mm:events:*",
        "channel": channel.encode(),
        "data": data.encode(),
    }


@pytest.mark.asyncio
async def test_subscriber_demultiplexes_channels_to_the_right_queues():
    script = [
        _msg("mm:events:fam1", '{"resource":"documents","family_id":"fam1"}'),
        _msg("mm:events:fam2", '{"resource":"members","family_id":"fam2"}'),
    ]
    sub = RealtimeSubscriber(FakeRedis(script))
    q1 = sub.register(["mm:events:fam1"])
    q2 = sub.register(["mm:events:fam2"])
    try:
        d1 = await asyncio.wait_for(q1.get(), timeout=1)
        d2 = await asyncio.wait_for(q2.get(), timeout=1)
        assert "documents" in d1 and "fam1" in d1
        assert "members" in d2 and "fam2" in d2
        # Each queue got ONLY its channel's message.
        assert q1.empty() and q2.empty()
    finally:
        sub.unregister(["mm:events:fam1"], q1)
        sub.unregister(["mm:events:fam2"], q2)
        await sub.aclose()


@pytest.mark.asyncio
async def test_subscriber_unregister_stops_delivery():
    script: list = [_msg("mm:events:famA", "first")]
    sub = RealtimeSubscriber(FakeRedis(script))
    qa = sub.register(["mm:events:famA"])
    qb = sub.register(["mm:events:famB"])
    try:
        assert await asyncio.wait_for(qa.get(), timeout=1) == "first"
        sub.unregister(["mm:events:famA"], qa)
        script.append(_msg("mm:events:famA", "after-unregister"))
        script.append(_msg("mm:events:famB", "for-b"))
        assert await asyncio.wait_for(qb.get(), timeout=1) == "for-b"
        assert qa.empty()  # nothing delivered after unregister
    finally:
        sub.unregister(["mm:events:famB"], qb)
        await sub.aclose()


@pytest.mark.asyncio
async def test_subscriber_restarts_after_a_crash():
    script: list = [RuntimeError("redis went away")]
    sub = RealtimeSubscriber(FakeRedis(script))
    q1 = sub.register(["mm:events:famX"])
    # Let the pump run into the scripted crash.
    for _ in range(10):
        await asyncio.sleep(0.01)
        if sub._task is not None and sub._task.done():  # noqa: SLF001
            break
    assert sub._task is not None and sub._task.done()  # noqa: SLF001

    # The next register restarts the pump; delivery resumes.
    script.append(_msg("mm:events:famX", "back-alive"))
    q2 = sub.register(["mm:events:famX"])
    try:
        assert await asyncio.wait_for(q2.get(), timeout=1) == "back-alive"
    finally:
        sub.unregister(["mm:events:famX"], q1)
        sub.unregister(["mm:events:famX"], q2)
        await sub.aclose()


# --- Auth end-to-end after the async Argon2id conversion ----------------------------


@pytest.mark.asyncio
async def test_login_refresh_and_change_password_still_work(client):
    body = await _register(client, "asyncauth@example.com")

    login = await client.post(
        "/auth/login", json={"email": "asyncauth@example.com", "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    tokens = login.json()
    assert tokens["access_token"] and tokens["refresh_token"]

    wrong = await client.post(
        "/auth/login", json={"email": "asyncauth@example.com", "password": "wrong password 123"}
    )
    assert wrong.status_code == 401

    refreshed = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 200, refreshed.text

    changed = await client.post(
        "/auth/change-password",
        json={"current_password": PASSWORD, "new_password": "an even longer passphrase"},
        headers=_auth(tokens["access_token"]),
    )
    assert changed.status_code == 200, changed.text
    # token_version bumped: the old token is dead, the caller carries on with the fresh pair
    # it was handed, and the new password logs in.
    assert (await client.get("/me", headers=_auth(tokens["access_token"]))).status_code == 401
    fresh = changed.json()["access_token"]
    assert (await client.get("/me", headers=_auth(fresh))).status_code == 200
    relogin = await client.post(
        "/auth/login",
        json={"email": "asyncauth@example.com", "password": "an even longer passphrase"},
    )
    assert relogin.status_code == 200, relogin.text
    assert body["recovery_code"]  # registration still surfaces the phrase once
