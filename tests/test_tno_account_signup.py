"""Zero-knowledge sign-up is verify-first when email verification is on.

Before the fix ``/auth/opaque/register/start`` answered 409 for a taken address (an
account-existence oracle) and ``/finish`` created the account, promoted a configured
operator address and issued a session with no inbox proof at all.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

import app.db as appdb
from app.config import get_settings
from app.models.email_challenge import EmailChallenge
from app.models.user import User
from app.security.opaque import oprf_blind
from tests.test_tno_account_support import (
    bearer,
    login,
    register,
    register_finish_body,
    register_start,
    sent_code,
)

pytestmark = pytest.mark.asyncio

PASSWORD = "Correct-Horse-Battery-77!"


async def _users(email: str) -> int:
    async with appdb.SessionLocal() as db:
        return int(await db.scalar(select(func.count()).where(User.email == email)) or 0)


async def test_the_sign_up_mail_carries_the_code_alone_and_asks_for_no_password(
    client, mail, verification_on
):
    """The password never reaches the server, so the mailed link (which asks for the sign-up
    password) could not finish this account. The mail carries the code and says where to
    enter it; the password sign-up's mail is unchanged."""
    email = "verify-mail@example.com"
    started, _ = await register_start(client, email=email, password=PASSWORD)
    assert started.status_code == 200, started.text
    await mail.flush()
    message = mail.to(email)[-1]
    code = sent_code(mail, email)
    assert message["subject"] == f"Your DossierMD code: {code}"
    assert message["text"] == (
        f"Enter this code to finish creating your DossierMD account: {code}\n\n"
        "Enter it in the browser or app where you started signing up.\n\n"
        "The code expires in 30 minutes. If this wasn't you, you can ignore this email."
    )
    assert "/verify-email" not in message["text"] and "password" not in message["text"].lower()
    assert "/verify-email" not in message.get("html", "")


async def test_finish_without_a_proven_code_creates_nothing(client, mail, verification_on):
    email = "verify-first@example.com"
    started, blind = await register_start(client, email=email, password=PASSWORD)
    assert started.status_code == 200, started.text
    start = started.json()
    assert start["verification_required"] is True
    body, _ = register_finish_body(start, blind, email=email, password=PASSWORD)

    missing = await client.post("/auth/opaque/register/finish", json=body)
    assert missing.status_code == 400
    assert missing.json()["detail"]["code"] == "email_code_required"

    wrong = await client.post("/auth/opaque/register/finish", json={**body, "email_code": "000000"})
    assert wrong.status_code == 400
    assert wrong.json()["detail"]["code"] == "code_invalid"
    for reply in (missing, wrong):
        assert "access_token" not in reply.text and "set-cookie" not in reply.headers
    assert await _users(email) == 0

    await mail.flush()
    done = await client.post(
        "/auth/opaque/register/finish", json={**body, "email_code": sent_code(mail, email)}
    )
    assert done.status_code == 201, done.text
    async with appdb.SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == email))
        assert user is not None and user.email_verified_at is not None
        assert user.opaque_record is not None and user.password_hash.startswith("$argon2id$")
    signed_in, _ = await login(client, email=email, password=PASSWORD)
    assert signed_in.status_code == 200, signed_in.text
    me = await client.get("/me", headers=bearer(done.json()))
    assert me.status_code == 200


async def test_a_configured_operator_address_is_not_promoted_before_the_code(
    client, mail, verification_on, monkeypatch
):
    email = "operator@example.com"
    monkeypatch.setattr(get_settings(), "superuser_emails", [email])
    started, blind = await register_start(client, email=email, password=PASSWORD)
    body, _ = register_finish_body(started.json(), blind, email=email, password=PASSWORD)

    refused = await client.post("/auth/opaque/register/finish", json={**body, "email_code": "1"})
    assert refused.status_code == 400
    assert await _users(email) == 0  # no row, so nothing to promote and no session

    await mail.flush()
    done = await client.post(
        "/auth/opaque/register/finish", json={**body, "email_code": sent_code(mail, email)}
    )
    assert done.status_code == 201, done.text
    async with appdb.SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == email))
        assert user.is_superuser is True  # promoted only once the address was proven


async def test_a_taken_address_is_indistinguishable_at_start(
    client, mail, verification_on, memory_auth_policy
):
    taken, fresh = "taken@example.com", "fresh@example.com"
    started, blind = await register_start(client, email=taken, password=PASSWORD)
    body, _ = register_finish_body(started.json(), blind, email=taken, password=PASSWORD)
    await mail.flush()
    assert (
        await client.post(
            "/auth/opaque/register/finish", json={**body, "email_code": sent_code(mail, taken)}
        )
    ).status_code == 201

    memory_auth_policy.advance(61)  # past the per-address mail cooldown
    again, blind_again = await register_start(client, email=taken, password=PASSWORD)
    other, _ = await register_start(client, email=fresh, password=PASSWORD)
    assert again.status_code == other.status_code == 200
    assert set(again.json()) == set(other.json())
    assert again.json()["verification_required"] is other.json()["verification_required"] is True

    # The owner is told by mail; the caller learns nothing and holds nothing completable.
    await mail.flush()
    assert any("already have" in m["subject"] for m in mail.to(taken))
    async with appdb.SessionLocal() as db:
        pending = await db.scalar(
            select(func.count())
            .select_from(EmailChallenge)
            .where(EmailChallenge.email == taken, EmailChallenge.consumed_at.is_(None))
        )
    assert pending == 0
    body2, _ = register_finish_body(again.json(), blind_again, email=taken, password=PASSWORD)
    refused = await client.post(
        "/auth/opaque/register/finish", json={**body2, "email_code": "123456"}
    )
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == "code_invalid"
    assert await _users(taken) == 1


async def test_the_code_only_finishes_the_ceremony_that_asked_for_it(client, mail, verification_on):
    """The mailed code is useless without the ceremony id the starter holds."""
    email = "bound@example.com"
    started, _ = await register_start(client, email=email, password=PASSWORD)
    await mail.flush()
    code = sent_code(mail, email)
    # Someone who read the inbox starts their own ceremony state by hand (no start call,
    # which would rotate the code): a made-up ceremony id.
    forged = {**started.json(), "ceremony_id": "f" * 32}
    blind_scalar, _ = oprf_blind(PASSWORD)
    body, _ = register_finish_body(forged, blind_scalar, email=email, password=PASSWORD)
    refused = await client.post("/auth/opaque/register/finish", json={**body, "email_code": code})
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == "code_invalid"
    assert await _users(email) == 0


async def test_starting_again_within_the_mail_cooldown_keeps_the_mailed_code(
    client, mail, verification_on, memory_auth_policy
):
    """Going back and starting again inside the per-address mail cooldown sends no new mail.
    The code already in the inbox must finish the new start: before the fix it belonged only
    to the first ceremony, so the screen said a code was sent and then refused the only one."""
    email = "restart@example.com"
    await register_start(client, email=email, password=PASSWORD)
    await mail.flush()
    code = sent_code(mail, email)
    sent_before = len(mail.to(email))

    again, blind = await register_start(client, email=email, password=PASSWORD)
    assert again.status_code == 200 and again.json()["verification_required"] is True
    await mail.flush()
    assert len(mail.to(email)) == sent_before  # the cooldown held: no second mail

    body, _ = register_finish_body(again.json(), blind, email=email, password=PASSWORD)
    done = await client.post("/auth/opaque/register/finish", json={**body, "email_code": code})
    assert done.status_code == 201, done.text
    assert await _users(email) == 1


async def test_starts_inside_the_cooldown_take_over_the_mailed_code_only_a_few_times(
    client, mail, verification_on, memory_auth_policy
):
    """A stranger who knows the address must not displace a pending sign-up without limit and
    without any mail: past the cap, a start inside the cooldown leaves the code where it is."""
    email = "displaced@example.com"
    await register_start(client, email=email, password=PASSWORD)
    await mail.flush()
    code = sent_code(mail, email)
    for _ in range(3):  # the cap: each start takes over the mailed code
        held, held_blind = await register_start(client, email=email, password=PASSWORD)
    past, past_blind = await register_start(client, email=email, password=PASSWORD)
    body, _ = register_finish_body(past.json(), past_blind, email=email, password=PASSWORD)
    refused = await client.post("/auth/opaque/register/finish", json={**body, "email_code": code})
    assert refused.status_code == 400 and await _users(email) == 0
    body, _ = register_finish_body(held.json(), held_blind, email=email, password=PASSWORD)
    kept = await client.post("/auth/opaque/register/finish", json={**body, "email_code": code})
    assert kept.status_code == 201, kept.text
    assert len(mail.to(email)) == 1


async def test_five_wrong_codes_end_the_ceremony(client, mail, verification_on):
    email = "guesses@example.com"
    started, blind = await register_start(client, email=email, password=PASSWORD)
    body, _ = register_finish_body(started.json(), blind, email=email, password=PASSWORD)
    await mail.flush()
    for _ in range(5):
        miss = await client.post(
            "/auth/opaque/register/finish", json={**body, "email_code": "000001"}
        )
        assert miss.status_code == 400
    late = await client.post(
        "/auth/opaque/register/finish", json={**body, "email_code": sent_code(mail, email)}
    )
    assert late.status_code == 400 and await _users(email) == 0


async def test_verification_off_keeps_the_instant_sign_up(client):
    account = await register(client, email="selfhost@example.com", password=PASSWORD)
    assert "access_token" in account["tokens"]
    dup, _ = await register_start(client, email="selfhost@example.com", password=PASSWORD)
    assert dup.status_code == 409
