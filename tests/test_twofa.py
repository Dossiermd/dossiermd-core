"""TOTP 2FA: enrol, login challenge, verify with code + recovery code, disable."""

from __future__ import annotations

import time

import pytest

from app.security import totp
from tests.account_acceptance import valid_acceptance
from tests.session_cases import forget_used_codes


def _auth(t: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {t}"}


def test_recovery_codes_carry_at_least_128_bits():
    """2FA recovery codes must be ≥128 bits (they were 32 bits — offline-crackable from a DB
    leak in a fraction of a second). Normalise the same way ``hash_recovery_code`` does, then
    measure the decoded entropy; also assert distinctness across a batch."""
    codes = totp.generate_recovery_codes(50)
    assert len(set(codes)) == 50  # no collisions
    for code in codes:
        norm = code.strip().lower().replace("-", "")
        raw = bytes.fromhex(norm)  # hex-encoded → must parse
        assert len(raw) * 8 >= 128, f"recovery code has only {len(raw) * 8} bits: {code!r}"


def test_legacy_short_recovery_code_still_verifies():
    """Back-compat: the hashing scheme is unchanged (unsalted SHA-256 of the normalised code),
    so a code minted under the old 32-bit format still verifies against its stored hash — no
    user is locked out; they upgrade to 128-bit on the next 2FA re-enable."""
    legacy = "a1b2-c3d4"
    stored = totp.hash_recovery_code(legacy)
    assert totp.hash_recovery_code("A1B2C3D4") == stored  # dash/case-insensitive normalisation


def _code(secret: str) -> str:
    return totp._hotp(secret, int(time.time()) // 30)


async def _register(client, email: str) -> str:
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "T",
            "family_name": "U",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["access_token"]


@pytest.mark.asyncio
async def test_totp_enrol_login_and_recovery(client):
    token = await _register(client, "2fa@example.com")
    h = _auth(token)

    # Enrol.
    setup = (
        await client.post("/auth/2fa/setup", headers=h, json={"current_password": PASSWORD})
    ).json()
    secret = setup["secret"]
    assert setup["uri"].startswith("otpauth://totp/")
    enable = await client.post(
        "/auth/2fa/enable",
        json={"code": _code(secret), "current_password": "correct horse battery staple"},
        headers=h,
    )
    assert enable.status_code == 200, enable.text
    recovery = enable.json()["recovery_codes"]
    assert len(recovery) == 10
    # The enable ended every session, the caller's own pair included; it continues
    # on the fresh pair the response carries.
    assert (await client.get("/auth/2fa/status", headers=h)).status_code == 401
    h = _auth(enable.json()["session"]["access_token"])

    assert (await client.get("/auth/2fa/status", headers=h)).json()["enabled"] is True

    # Login now returns a challenge, not tokens.
    login = await client.post(
        "/auth/login", json={"email": "2fa@example.com", "password": "correct horse battery staple"}
    )
    assert login.status_code == 200, login.text
    body = login.json()
    assert body["totp_required"] is True and "access_token" not in body
    challenge = body["challenge"]

    # Wrong code rejected; correct code issues tokens.
    bad = await client.post("/auth/2fa/verify", json={"challenge": challenge, "code": "000000"})
    assert bad.status_code == 400
    await forget_used_codes()
    ok = await client.post("/auth/2fa/verify", json={"challenge": challenge, "code": _code(secret)})
    assert ok.status_code == 200, ok.text
    assert ok.json()["access_token"]

    # A recovery code works once, then is consumed.
    login2 = (
        await client.post(
            "/auth/login",
            json={"email": "2fa@example.com", "password": "correct horse battery staple"},
        )
    ).json()
    rc = recovery[0]
    first = await client.post(
        "/auth/2fa/verify", json={"challenge": login2["challenge"], "code": rc}
    )
    assert first.status_code == 200, first.text
    login3 = (
        await client.post(
            "/auth/login",
            json={"email": "2fa@example.com", "password": "correct horse battery staple"},
        )
    ).json()
    reused = await client.post(
        "/auth/2fa/verify", json={"challenge": login3["challenge"], "code": rc}
    )
    assert reused.status_code == 400  # already consumed; verification never ends a session

    # Disable with a current code → login returns tokens directly again.
    await forget_used_codes()
    h2 = _auth(first.json()["access_token"])  # the recovery-verified session
    dis = await client.post(
        "/auth/2fa/disable", json={"current_password": PASSWORD, "code": _code(secret)}, headers=h2
    )
    assert dis.status_code == 200, dis.text
    after = await client.post(
        "/auth/login", json={"email": "2fa@example.com", "password": "correct horse battery staple"}
    )
    assert after.json()["access_token"]  # no challenge anymore


PASSWORD = "correct horse battery staple"
