"""Recovery saving is explicit, owner-scoped and bound to the current generation."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

import app.db as db
from app.models.user import User
from app.security import totp
from tests.account_takeover_support import add_passkey
from tests.session_cases import forget_used_codes
from tests.test_devices import PASSWORD, _auth, _register

PATH = "/auth/2fa/recovery/acknowledge"
NOW = datetime(2026, 10, 18, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def fixed_authenticator_time(monkeypatch):
    monkeypatch.setattr(totp, "time", SimpleNamespace(time=lambda: 1792324800.0))


def _code(secret):
    return totp._hotp(secret, 1792324800 // 30)


async def enrolled(client, email="ack@example.com"):
    reg = await _register(client, email)
    headers = _auth(reg["access_token"])
    setup = await client.post(
        "/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD}
    )
    body = {"current_password": PASSWORD, "code": _code(setup.json()["secret"])}
    first = await client.post("/auth/2fa/enable", headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert UUID(first.json()["recovery_generation"])
    # The first enable ended every session; go on with the fresh pair.
    reg = {**reg, **first.json()["session"]}
    headers = _auth(reg["access_token"])
    return reg, headers, body, first.json()


async def snapshot():
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        return (
            user.totp_recovery_generation,
            user.totp_recovery_acknowledged_at,
            user.totp_recovery,
            user.token_version,
            user.totp_secret,
        )


def assert_no_store(response):
    assert "no-store" in response.headers["cache-control"]


async def test_old_generation_cannot_acknowledge_replacements(client, monkeypatch):
    _, headers, body, first = await enrolled(client)
    generation = first["recovery_generation"]
    status = await client.get("/auth/2fa/status", headers=headers)
    assert_no_store(status)
    assert status.json() == {
        "enabled": True,
        "recovery_acknowledged": False,
        "recovery_codes_remaining": 10,
        "has_passkey": False,
    }
    before = await snapshot()
    from app.api import auth

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(auth, "datetime", FixedClock)
    acknowledged = await client.post(
        PATH, headers=headers, json={"recovery_generation": generation, "saved": True}
    )
    assert acknowledged.status_code == 204
    assert acknowledged.content == b""
    assert_no_store(acknowledged)
    saved = await snapshot()
    assert saved[1].replace(tzinfo=UTC) == NOW
    assert (saved[0], *saved[2:]) == (before[0], *before[2:])
    again = await client.post(
        PATH, headers=headers, json={"recovery_generation": generation, "saved": True}
    )
    assert again.status_code == 204
    assert await snapshot() == saved
    assert (await client.get("/auth/2fa/status", headers=headers)).json()["recovery_acknowledged"]
    monkeypatch.setattr(auth, "datetime", datetime)
    await forget_used_codes()
    replacement = await client.post("/auth/2fa/enable", headers=headers, json=body)
    assert replacement.status_code == 200
    assert replacement.json()["recovery_generation"] != generation
    headers = _auth(replacement.json()["session"]["access_token"])
    stale = await client.post(
        PATH, headers=headers, json={"recovery_generation": generation, "saved": True}
    )
    assert (stale.status_code, stale.json()) == (409, {"detail": "recovery_codes_replaced"})
    assert_no_store(stale)
    assert (await client.get("/auth/2fa/status", headers=headers)).json() == {
        "enabled": True,
        "recovery_acknowledged": False,
        "recovery_codes_remaining": 10,
        "has_passkey": False,
    }


@pytest.mark.parametrize("saved", [None, False, 1, 0, "true", "True", {}, []])
async def test_saved_must_be_literal_boolean_true(client, saved):
    _, headers, _, first = await enrolled(client)
    before = await snapshot()
    body = {"recovery_generation": first["recovery_generation"]}
    if saved is not None:
        body["saved"] = saved
    response = await client.post(PATH, headers=headers, json=body)
    assert response.status_code == 422
    assert_no_store(response)
    assert await snapshot() == before


@pytest.mark.parametrize("generation", ["not-a-uuid", None])
async def test_malformed_generation_is_rejected(client, generation):
    _, headers, _, _ = await enrolled(client)
    before = await snapshot()
    response = await client.post(
        PATH, headers=headers, json={"recovery_generation": generation, "saved": True}
    )
    assert response.status_code == 422
    assert await snapshot() == before


async def test_recovery_signin_consumes_once_and_disable_clears_metadata(client):
    _, headers, body, first = await enrolled(client)
    # Abandoning saving neither blocks factor sign-in nor turns the factor off.
    login = await client.post(
        "/auth/login", json={"email": "ack@example.com", "password": PASSWORD}
    )
    challenge = login.json()["challenge"]
    await forget_used_codes()
    verify = await client.post(
        "/auth/2fa/verify", json={"challenge": challenge, "code": body["code"]}
    )
    assert verify.status_code == 200
    login = await client.post(
        "/auth/login", json={"email": "ack@example.com", "password": PASSWORD}
    )
    verify = await client.post(
        "/auth/2fa/verify",
        json={"challenge": login.json()["challenge"], "code": first["recovery_codes"][0]},
    )
    assert verify.status_code == 200
    assert (await client.get("/auth/2fa/status", headers=headers)).json()[
        "recovery_codes_remaining"
    ] == 9
    replay_login = await client.post(
        "/auth/login", json={"email": "ack@example.com", "password": PASSWORD}
    )
    replay = await client.post(
        "/auth/2fa/verify",
        json={"challenge": replay_login.json()["challenge"], "code": first["recovery_codes"][0]},
    )
    assert replay.status_code == 400
    assert (await client.get("/auth/2fa/status", headers=headers)).json()[
        "recovery_codes_remaining"
    ] == 9
    await client.post(
        PATH,
        headers=headers,
        json={"recovery_generation": first["recovery_generation"], "saved": True},
    )
    await forget_used_codes()
    disabled = await client.post("/auth/2fa/disable", headers=headers, json=body)
    assert disabled.status_code == 200, disabled.text
    headers = _auth(disabled.json()["session"]["access_token"])
    assert (await snapshot())[:3] == (None, None, None)
    assert (await client.get("/auth/2fa/status", headers=headers)).json() == {
        "enabled": False,
        "recovery_acknowledged": False,
        "recovery_codes_remaining": 0,
        "has_passkey": False,
    }
    response = await client.post(
        PATH,
        headers=headers,
        json={"recovery_generation": first["recovery_generation"], "saved": True},
    )
    assert (response.status_code, response.json()) == (409, {"detail": "recovery_codes_replaced"})


async def test_foreign_generation_and_disabled_account_are_indistinguishable(client):
    _, headers, _, first = await enrolled(client)
    before = await snapshot()
    mismatch = await client.post(
        PATH, headers=headers, json={"recovery_generation": str(uuid4()), "saved": True}
    )
    assert mismatch.status_code == 409
    assert await snapshot() == before
    other = await _register(client, "other-ack@example.com")
    foreign = await client.post(
        PATH,
        headers=_auth(other["access_token"]),
        json={"recovery_generation": first["recovery_generation"], "saved": True},
    )
    assert (foreign.status_code, foreign.json()) == (mismatch.status_code, mismatch.json())


@pytest.mark.parametrize("proof", ["password", "factor", "missing_password"])
async def test_bad_reissue_proof_does_not_rotate(client, proof):
    _, headers, body, _ = await enrolled(client)
    before = await snapshot()
    body = dict(body)
    if proof == "password":
        body["current_password"] = "wrong-password"
    elif proof == "factor":
        body["code"] = "wrong-factor"
    else:
        del body["current_password"]
    response = await client.post("/auth/2fa/enable", headers=headers, json=body)
    assert response.status_code == (422 if proof == "missing_password" else 400)
    refusal = {
        "password": "current password is incorrect",
        "factor": "invalid two-factor code",
    }.get(proof)
    assert refusal is None or response.json()["detail"] == refusal
    assert await snapshot() == before


@pytest.mark.parametrize("revocation", ["version", "device", "deleted", "missing"])
async def test_rejected_session_cannot_acknowledge(client, revocation):
    reg, headers, _, first = await enrolled(client)
    before = await snapshot()
    if revocation == "version":
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User))).scalar_one()
            user.token_version += 1
            await session.commit()
    elif revocation == "device":
        assert (await client.post("/auth/logout", headers=headers)).status_code == 204
    elif revocation == "deleted":
        async with db.SessionLocal() as session:
            await session.delete((await session.execute(select(User))).scalar_one())
            await session.commit()
    else:
        headers = {}
    response = await client.post(
        PATH,
        headers=headers,
        json={"recovery_generation": first["recovery_generation"], "saved": True},
    )
    assert response.status_code == 401
    assert_no_store(response)
    if revocation != "deleted":
        assert (await snapshot())[:3] == before[:3]


async def test_primary_factor_challenge_does_not_stamp_until_completion(client):
    from tests.test_devices import DEV_A

    reg, headers, body, _ = await enrolled(client)
    before = (await client.get("/me/devices", headers=headers)).json()[0]
    client.headers["User-Agent"] = "Mozilla Linux Firefox/130"
    login = await client.post(
        "/auth/login",
        headers={"X-Device-Id": DEV_A},
        json={"email": "ack@example.com", "password": PASSWORD},
    )
    assert login.status_code == 200 and login.json()["totp_required"]
    assert (await client.get("/me/devices", headers=headers)).json()[0] == before
    await forget_used_codes()
    finished = await client.post(
        "/auth/2fa/verify",
        headers={"X-Device-Id": DEV_A},
        json={"challenge": login.json()["challenge"], "code": body["code"]},
    )
    assert finished.status_code == 200
    # Signing in again on this installation ended its earlier session.
    headers = _auth(finished.json()["access_token"])
    row = (await client.get("/me/devices", headers=headers)).json()[0]
    assert row["created_at"] == before["created_at"]
    assert (row["os_name"], row["browser_name"]) == ("Linux", "Firefox")


async def test_status_says_whether_the_account_has_a_passkey(client):
    _, headers, _, _ = await enrolled(client)
    assert (await client.get("/auth/2fa/status", headers=headers)).json()["has_passkey"] is False
    await add_passkey("ack@example.com")
    assert (await client.get("/auth/2fa/status", headers=headers)).json()["has_passkey"] is True
