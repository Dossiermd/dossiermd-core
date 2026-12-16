"""TOTP 2FA: enrol, login challenge, verify with code + recovery code, disable."""

from __future__ import annotations

import time

import pytest

from app.security import totp
from tests.account_acceptance import valid_acceptance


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
    setup = (await client.post("/auth/2fa/setup", headers=h)).json()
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
    assert body["totp_required"] is True and body["access_token"] is None
    challenge = body["challenge"]
    # An installed app may still hold a older challenge after a deployment.
    import jwt

    from app.config import get_settings
    from app.security.tokens import decode_token

    settings = get_settings()
    old = decode_token(challenge, expected_type="twofa")
    for claim in ("iss", "aud", "av", "realm"):
        old.pop(claim, None)
    challenge = jwt.encode(
        old, settings.jwt_secret.get_secret_value(), algorithm=settings.jwt_algorithm
    )

    # Wrong code rejected; correct code issues tokens.
    bad = await client.post("/auth/2fa/verify", json={"challenge": challenge, "code": "000000"})
    assert bad.status_code == 400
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
    h2 = _auth(first.json()["access_token"])  # the recovery-verified session
    dis = await client.post("/auth/2fa/disable", json={"code": _code(secret)}, headers=h2)
    assert dis.status_code == 204, dis.text
    after = await client.post(
        "/auth/login", json={"email": "2fa@example.com", "password": "correct horse battery staple"}
    )
    assert after.json()["access_token"]  # no challenge anymore


PASSWORD = "correct horse battery staple"


@pytest.mark.asyncio
async def test_prepare_first_enable_ends_other_sessions_and_keeps_the_caller(client):
    """In prepare, turning the authenticator app on ends every other session, as in
    enforce; the caller gets a fresh pair for its own device. The reissue mints nothing."""
    from sqlalchemy import select

    from app import db
    from app.config import get_settings
    from app.models import AuthSecurityNotice, User
    from app.models.family import Membership
    from app.security.tokens import decode_token

    assert get_settings().session_mode == "prepare"
    email = "2fa-cut@example.com"
    reg = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PASSWORD,
            "display_name": "T",
            "family_name": "U",
            "country": "GB",
        },
        headers={"X-Device-Id": "device-2fa-AAAA"},
    )
    assert reg.status_code == 201, reg.text
    caller = reg.json()
    other = (
        await client.post(
            "/auth/login",
            json={"email": email, "password": PASSWORD},
            headers={"X-Device-Id": "device-2fa-BBBB"},
        )
    ).json()
    h = _auth(caller["access_token"])
    devices = (await client.get("/me/devices", headers=h)).json()
    assert len(devices) == 2

    secret = (await client.post("/auth/2fa/setup", headers=h)).json()["secret"]
    turned_on = await client.post(
        "/auth/2fa/enable", json={"code": _code(secret), "current_password": PASSWORD}, headers=h
    )
    assert turned_on.status_code == 200, turned_on.text
    pair = turned_on.json()["session"]
    assert set(pair) >= {"access_token", "refresh_token"}
    assert "transport" not in pair  # a prepare JWT pair, not an enforce session

    # Every earlier credential is dead: the other device's and the caller's own.
    for tokens in (other, caller):
        me = await client.get("/me", headers=_auth(tokens["access_token"]))
        assert me.status_code == 401, me.text
        refreshed = await client.post(
            "/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
        )
        assert refreshed.status_code == 401, refreshed.text
        assert refreshed.json()["detail"]["code"] == "revoked"

    # The fresh pair stays on the caller's device and works; the other device is signed out.
    claims = decode_token(pair["access_token"], expected_type="access")
    assert claims["did"] == decode_token(caller["access_token"], expected_type="access")["did"]
    fresh = _auth(pair["access_token"])
    assert (await client.get("/auth/2fa/status", headers=fresh)).json()["enabled"] is True
    devices = (await client.get("/me/devices", headers=fresh)).json()
    assert [d["current"] for d in devices] == [True]
    refreshed = await client.post("/auth/refresh", json={"refresh_token": pair["refresh_token"]})
    assert refreshed.status_code == 200, refreshed.text

    # As in enforce, the cut leaves one durable notice, projected to the owner's bell.
    async with db.SessionLocal() as s:
        user_id = await s.scalar(select(User.id).where(User.email == email))
        family_id = await s.scalar(
            select(Membership.family_id).where(Membership.user_id == user_id)
        )

    async def notice_kinds():
        async with db.SessionLocal() as s:
            return list(
                await s.scalars(
                    select(AuthSecurityNotice.kind).where(AuthSecurityNotice.user_id == user_id)
                )
            )

    assert await notice_kinds() == ["twofa_enable"]
    bell = await client.get(f"/families/{family_id}/notifications", headers=fresh)
    assert bell.status_code == 200, bell.text
    assert "twofa_enable" in {n["kind"] for n in bell.json()}

    # "Get new recovery codes" keeps every session and returns none.
    fresh = _auth(refreshed.json()["access_token"])
    reissue = await client.post(
        "/auth/2fa/enable",
        json={"code": _code(secret), "current_password": PASSWORD},
        headers=fresh,
    )
    assert reissue.status_code == 200, reissue.text
    assert reissue.json()["session"] is None
    assert (await client.get("/me", headers=fresh)).status_code == 200
    assert await notice_kinds() == ["twofa_enable"]  # prepare's reissue adds no notice
