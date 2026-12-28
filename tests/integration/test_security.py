"""Critical paths: security & account recovery — 2FA/TOTP, passkeys, recovery phrase,
password reset by email, change email, cross-connection member linking, account closure.

One happy path per feature (deep edge cases live in the per-feature test_*.py). All drive
the live ASGI app over the in-memory SQLite harness.

Coverage / notes:
- 2FA/TOTP ...................... enrol → login challenge → verify → tokens (test_twofa.py).
- Passkeys ...................... register account → list passkeys (empty) + delete-404. The
  full WebAuthn register/login *ceremony* needs a real virtual authenticator (py_webauthn),
  so it's delegated to tests/test_passkeys.py; here we assert the auth-gated management
  surface, which is all that's assertable without an authenticator. (register/begin isn't
  exercised because it needs Redis to stash the challenge, and the harness has none.)
- Recovery phrase / recover-account ... register mints a phrase → reset the password with it.
- Password reset by email ....... request (204) → token captured from the emailed link via a
  monkeypatched sender → the reset link returns no session.
- Change email ................. switch address, old session dies, new address authenticates.
- Member linking across a connection ... two connected units propose + confirm a MemberLink.
- Account closure .............. close (keep shares) → 200 + session dead.
"""

from __future__ import annotations

import re
import time

import pytest

from app.security import totp
from tests.account_acceptance import valid_acceptance
from tests.capability_client import reset_password
from tests.integration.helpers import PASSWORD, add_member, register
from tests.session_cases import forget_used_codes
from tests.test_reset_enforcement import _release


def _code(secret: str) -> str:
    """The current TOTP code for a shared secret (same computation as tests/test_twofa.py)."""
    return totp._hotp(secret, int(time.time()) // 30)


@pytest.mark.asyncio
async def test_totp_enrol_login_and_verify(client):
    """auth.py 2fa: setup → enable → login returns a challenge → verify issues tokens."""
    ctx = await register(client, "sec-2fa@example.com")

    setup = (
        await client.post("/auth/2fa/setup", headers=ctx.h, json={"current_password": PASSWORD})
    ).json()
    secret = setup["secret"]
    assert setup["uri"].startswith("otpauth://totp/")

    enable = await client.post(
        "/auth/2fa/enable",
        json={"code": _code(secret), "current_password": PASSWORD},
        headers=ctx.h,
    )
    assert enable.status_code == 200, enable.text
    assert len(enable.json()["recovery_codes"]) == 10
    # The enable ended every session; the caller goes on with the fresh pair.
    fresh = {"Authorization": f"Bearer {enable.json()['session']['access_token']}"}
    assert (await client.get("/auth/2fa/status", headers=fresh)).json()["enabled"] is True

    # Login no longer yields tokens directly — it returns a second-factor challenge.
    login = await client.post(
        "/auth/login", json={"email": "sec-2fa@example.com", "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    body = login.json()
    assert body["totp_required"] is True and "access_token" not in body

    # The current code clears the challenge and issues tokens.
    await forget_used_codes()
    ok = await client.post(
        "/auth/2fa/verify", json={"challenge": body["challenge"], "code": _code(secret)}
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["access_token"]


@pytest.mark.asyncio
async def test_passkeys_management_surface(client):
    """passkeys.py: a fresh account has no passkeys; deleting a missing one is a clean 404.

    The WebAuthn ceremony itself needs a real authenticator — delegated to test_passkeys.py.
    """
    assert (await client.get("/auth/passkeys")).status_code == 401  # auth-gated

    ctx = await register(client, "sec-passkey@example.com")
    listed = await client.get("/auth/passkeys", headers=ctx.h)
    assert listed.status_code == 200 and listed.json() == []

    missing = await client.request(
        "DELETE",
        "/auth/passkeys/00000000-0000-0000-0000-000000000000",
        headers=ctx.h,
        json={"current_password": PASSWORD},
    )
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_recover_account_with_recovery_phrase(client):
    """auth.py recover-account: the sign-up recovery phrase resets a locked-out password."""
    reg = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "sec-recover@example.com",
            "password": PASSWORD,
            "display_name": "R",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert reg.status_code == 201, reg.text
    phrase = reg.json()["recovery_code"]
    assert len(phrase.split()) == 24  # a 24-word BIP39 mnemonic

    ok = await client.post(
        "/auth/recover-account",
        json={
            "email": "sec-recover@example.com",
            "recovery_code": phrase,
            "new_password": "a brand new strong password 1",
        },
    )
    assert ok.status_code == 204, ok.text
    assert ok.content == b""

    # The new password authenticates; the old one no longer does.
    good = await client.post(
        "/auth/login",
        json={"email": "sec-recover@example.com", "password": "a brand new strong password 1"},
    )
    assert good.status_code == 200
    old = await client.post(
        "/auth/login", json={"email": "sec-recover@example.com", "password": PASSWORD}
    )
    assert old.status_code == 401


@pytest.mark.asyncio
async def test_password_reset_by_email(client, monkeypatch):
    """auth.py request-reset + the reset link: 204 email → token from the link → the new password
    waits 72 hours and no session is returned. The reset token isn't returned by the API, so we capture the emailed link via a
    monkeypatched sender (the token rides ``{web}/reset?token=<jwt>``)."""

    sent: list[dict] = []

    class _CapturingSender:
        async def send(self, *, to: str, subject: str, text: str) -> None:
            sent.append({"to": to, "text": text})

    monkeypatch.setattr("app.services.email.get_email_sender", lambda: _CapturingSender())

    await register(client, "sec-reset@example.com")
    req = await client.post("/auth/request-reset", json={"email": "sec-reset@example.com"})
    assert req.status_code == 204, req.text

    # The reset mail is spawned, not awaited: let it finish before reading the capture.
    from app.services.email import drain_spawned_emails

    await drain_spawned_emails(timeout=10)
    assert sent and sent[0]["to"] == "sec-reset@example.com"
    token = re.search(r"token=(\S+)", sent[0]["text"]).group(1)

    reset = await reset_password(client, token, "post reset strong password 1")
    assert reset.status_code == 202, reset.text
    assert set(reset.json()) == {"held", "release_at"}
    assert await _release() == 1

    good = await client.post(
        "/auth/login",
        json={"email": "sec-reset@example.com", "password": "post reset strong password 1"},
    )
    assert good.status_code == 200


@pytest.mark.asyncio
async def test_change_email_switches_address_and_kills_session(client):
    """auth.py change-email: password re-auth switches the address; the old session dies and
    the new address authenticates."""
    ctx = await register(client, "sec-old@example.com")
    resp = await client.post(
        "/auth/change-email",
        headers=ctx.h,
        json={"new_email": "sec-new@example.com", "current_password": PASSWORD},
    )
    assert resp.status_code == 204, resp.text

    # token_version bumped → the old access token is dead.
    assert (await client.get("/me", headers=ctx.h)).status_code == 401

    good = await client.post(
        "/auth/login", json={"email": "sec-new@example.com", "password": PASSWORD}
    )
    assert good.status_code == 200, good.text
    gone = await client.post(
        "/auth/login", json={"email": "sec-old@example.com", "password": PASSWORD}
    )
    assert gone.status_code == 401


@pytest.mark.asyncio
async def test_member_link_across_connection(client):
    """links.py: two units connect, then propose + confirm a cross-unit identity link."""
    a = await register(client, "sec-link-a@example.com")
    b = await register(client, "sec-link-b@example.com")

    conn = await client.post(
        f"/units/{a.family_id}/connections", json={"target_family_id": b.family_id}, headers=a.h
    )
    assert conn.status_code == 201, conn.text
    conn_id = conn.json()["id"]
    assert (await client.post(f"/connections/{conn_id}/accept", headers=b.h)).status_code == 200

    # A tracks "Sibling" locally; that person is B's own self record.
    sibling = await add_member(client, a, "Sibling")
    proposal = await client.post(
        f"/families/{a.family_id}/connections/{conn_id}/links",
        json={"member_id": sibling},
        headers=a.h,
    )
    assert proposal.status_code == 201, proposal.text
    link = proposal.json()
    assert link["status"] == "pending" and link["b_member_id"] is None

    confirmed = await client.post(
        f"/families/{b.family_id}/links/{link['id']}/confirm",
        json={"member_id": b.self_member_id},
        headers=b.h,
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"
    assert confirmed.json()["b_member_id"] == b.self_member_id


@pytest.mark.asyncio
async def test_close_account_keep_shares(client):
    """auth.py close-account: closing with keep-shares deactivates the account (session dies)."""
    ctx = await register(client, "sec-close@example.com")
    resp = await client.post(
        "/auth/close-account",
        json={"confirm": True, "shared_data": "keep", "password": PASSWORD},
        headers=ctx.h,
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["closed"] is True
    assert (await client.get("/me", headers=ctx.h)).status_code == 401
