"""Verify-first signup / email change / link flows. Verification is ON here."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from tests.account_acceptance import valid_acceptance
from tests.capability_client import invite_accept
from tests.invitation_helpers import complete_invite_accept, complete_invite_signup
from tests.window_counter import CountsInWindow


async def _verify_link(client, token, body=None, headers=None):  # type: ignore[no-untyped-def]
    """Open the mailed /verify-email#token= link, then confirm with its handle."""
    opened = await client.post(
        "/capabilities/open", json={"purpose": "verify_email", "token": token}
    )
    if opened.status_code != 200:
        return opened
    return await client.post(
        "/capabilities/verify_email/confirm",
        json=body or {},
        headers={**(headers or {}), "X-Capability-Handle": opened.json()["handle"]},
    )


pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("verification_on")]

PASSWORD = "correct horse battery staple"


def _body(email: str, **over) -> dict:
    body = {
        "email": email,
        "password": PASSWORD,
        "display_name": "Ada",
        "family_name": "Ada's",
        "country": "GB",
        "acceptance": valid_acceptance(),
    }
    body.update(over)
    return body


async def _signup(client, mail, email: str) -> dict:
    """Register, then confirm with the mailed code; returns the RegisterResponse JSON."""
    r = await client.post("/auth/register", json=_body(email))
    assert r.status_code == 202, r.text
    await mail.flush()
    r = await client.post(
        "/auth/register/verify",
        json={"email": email, "code": mail.last_code(email), "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    return r.json()


def _auth(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


async def _count_users(email: str) -> int:
    from app.db import SessionLocal  # rebound to the test DB by the `client` fixture
    from app.models.user import User

    async with SessionLocal() as s:
        return (
            await s.execute(select(func.count()).select_from(User).where(User.email == email))
        ).scalar_one()


async def test_register_is_identical_for_new_and_taken_addresses(
    client, mail, memory_auth_policy
) -> None:
    await _signup(client, mail, "taken@example.com")
    memory_auth_policy.advance(61)
    mail.sent.clear()
    new = await client.post("/auth/register", json=_body("fresh@example.com"))
    taken = await client.post("/auth/register", json=_body("taken@example.com"))
    assert new.status_code == taken.status_code == 202
    assert new.json() == taken.json() == {"status": "verification_sent"}
    assert new.headers.get("cache-control") == taken.headers.get("cache-control")
    assert "no-store" in (new.headers.get("cache-control") or "")
    await mail.flush()
    assert mail.last_code("fresh@example.com")
    assert mail.to("taken@example.com")[-1]["subject"] == "You already have a DossierMD account"
    assert await _count_users("fresh@example.com") == 0  # nothing exists before verify


async def test_verify_creates_a_verified_account_with_a_recovery_phrase(client, mail) -> None:
    out = await _signup(client, mail, "ada@example.com")
    assert out["access_token"] and out["refresh_token"] and out["recovery_code"]
    me = (await client.get("/me", headers=_auth(out["access_token"]))).json()
    assert me["email"] == "ada@example.com"
    assert (me["date_style"], me["time_style"]) == ("auto", "auto")
    assert me["email_status"] == "verified"
    assert len(me["units"]) == 1


async def test_complete_signup_enforces_password_before_consuming(client, mail) -> None:
    from app.db import SessionLocal
    from app.models.email_challenge import EmailChallenge
    from app.models.user import User

    email = "complete-password@example.com"
    r = await client.post("/auth/register", json=_body(email))
    assert r.status_code == 202
    await mail.flush()
    signup_code = mail.last_code(email)
    async with SessionLocal() as s:
        ch = (
            await s.execute(select(EmailChallenge).where(EmailChallenge.email == email))
        ).scalar_one()
        for password, code, attempts in [
            (None, "password_required", 0),
            ("wrong password", "password_mismatch", 1),
        ]:
            response = await client.post(
                "/auth/register/verify",
                json={"email": email, "code": signup_code, "password": password},
            )
            assert response.status_code == 400, response.text
            assert response.json()["detail"]["code"] == code
            await s.refresh(ch)
            assert ch.consumed_at is None and ch.payload is not None
            assert ch.attempts == attempts
            assert (
                await s.execute(select(User).where(User.email == email))
            ).scalar_one_or_none() is None
        response = await client.post(
            "/auth/register/verify",
            json={"email": email, "code": signup_code, "password": PASSWORD},
        )
        assert response.status_code == 201, response.text
        assert response.json()["access_token"] and response.json()["recovery_code"]
        await s.refresh(ch)
        assert ch.consumed_at is not None and ch.payload is None
        user = (await s.execute(select(User).where(User.email == email))).scalar_one()
        assert user.email_verified_at is not None


async def test_verify_matches_case_insensitively(client, mail) -> None:
    r = await client.post("/auth/register", json=_body("Ada.Case@Example.COM "))
    assert r.status_code == 202
    await mail.flush()
    code = mail.last_code("ada.case@example.com")
    r = await client.post(
        "/auth/register/verify",
        json={"email": "ada.case@EXAMPLE.com", "code": code, "password": PASSWORD},
    )
    assert r.status_code == 201, r.text


async def test_wrong_code_is_400_never_401_or_403(client, mail) -> None:
    await client.post("/auth/register", json=_body("w@example.com"))
    await mail.flush()
    code = mail.last_code("w@example.com")
    wrong = "000000" if code != "000000" else "111111"
    r = await client.post(
        "/auth/register/verify",
        json={"email": "w@example.com", "code": wrong, "password": PASSWORD},
    )
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "code_invalid"
    r = await client.post(
        "/auth/register/verify",
        json={"email": "nobody@example.com", "code": "123456", "password": PASSWORD},
    )
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "code_invalid"


@pytest.mark.parametrize("confirmation", ["code", "link"])
async def test_superseded_signup_cannot_be_confirmed_with_the_owners_password(
    client, mail, confirmation, memory_auth_policy
) -> None:
    from app.db import SessionLocal
    from app.models.email_challenge import EmailChallenge

    email = "swapped@example.com"
    owner = await client.post("/auth/register", json=_body(email))
    assert owner.status_code == 202, owner.text
    await mail.flush()
    memory_auth_policy.advance(61)
    second = await client.post(
        "/auth/register", json=_body(email, password="second password 456", display_name="Other")
    )
    assert second.status_code == 202, second.text
    await mail.flush()
    if confirmation == "code":
        r = await client.post(
            "/auth/register/verify",
            json={"email": email, "code": mail.last_code(email), "password": PASSWORD},
        )
    else:
        r = await _verify_link(client, mail.last_link_token(email), {"password": PASSWORD})
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == {
        "code": "password_mismatch",
        "message": "That password doesn't match this sign-up. Check it, or start the sign-up "
        "again to get a new code.",
    }
    assert await _count_users(email) == 0
    async with SessionLocal() as s:
        ch = (
            await s.execute(select(EmailChallenge).where(EmailChallenge.email == email))
        ).scalar_one()
        assert ch.consumed_at is None and ch.payload is not None
        assert ch.payload["display_name"] == "Other"
        assert ch.attempts == 1


@pytest.mark.parametrize("password_body", [{}, {"password": None}, {"password": ""}])
async def test_code_without_password_is_refused_before_challenge_lookup(
    client, mail, monkeypatch, password_body
) -> None:
    from app.db import SessionLocal
    from app.models.email_challenge import EmailChallenge
    from app.services import email_verification as ev

    email = "missing-password@example.com"
    await client.post("/auth/register", json=_body(email))
    await mail.flush()

    async def unexpected_lookup(*args):
        raise AssertionError("A missing password must be refused before challenge lookup")

    monkeypatch.setattr(ev, "pending_signup", unexpected_lookup)
    r = await client.post(
        "/auth/register/verify",
        json={"email": email, "code": mail.last_code(email), **password_body},
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == {
        "code": "password_required",
        "message": "Enter the password you chose when you signed up.",
    }
    assert await _count_users(email) == 0
    async with SessionLocal() as s:
        ch = (
            await s.execute(select(EmailChallenge).where(EmailChallenge.email == email))
        ).scalar_one()
        assert ch.consumed_at is None and ch.payload is not None
        assert ch.attempts == 0


@pytest.mark.parametrize("password_confirmation", ["code", "link"])
async def test_code_and_password_misses_share_the_attempt_limit(
    client, mail, password_confirmation
) -> None:
    from app.db import SessionLocal
    from app.models.email_challenge import EmailChallenge
    from app.services import email_verification as ev

    email = "combined-misses@example.com"
    await client.post("/auth/register", json=_body(email))
    await mail.flush()
    code, token = mail.last_code(email), mail.last_link_token(email)
    wrong = "000000" if code != "000000" else "111111"
    for attempt, expected in enumerate(
        [
            "code_invalid",
            "password_mismatch",
            "code_invalid",
            "password_mismatch",
            "password_mismatch",
        ],
        start=1,
    ):
        if expected == "password_mismatch" and password_confirmation == "link":
            r = await _verify_link(client, token, {"password": "wrong"})
        else:
            r = await client.post(
                "/auth/register/verify",
                json={
                    "email": email,
                    "code": wrong if expected == "code_invalid" else code,
                    "password": "wrong",
                },
            )
        assert r.status_code == 400, r.text
        assert r.json()["detail"]["code"] == expected
        async with SessionLocal() as s:
            ch = (
                await s.execute(select(EmailChallenge).where(EmailChallenge.email == email))
            ).scalar_one()
            assert ch.attempts == attempt
            assert ch.consumed_at is None and ch.payload is not None
            assert ev.is_live(ch) == (attempt < 5)
    r = await client.post(
        "/auth/register/verify", json={"email": email, "code": code, "password": PASSWORD}
    )
    assert r.status_code == 400 and r.json()["detail"]["code"] == "code_invalid"
    # A burned link no longer opens: the uniform capability refusal.
    r = await _verify_link(client, token, {"password": PASSWORD})
    assert r.status_code == 404 and r.json() == {"detail": {"code": "capability_unavailable"}}
    assert await _count_users(email) == 0


async def test_burn_then_resend_recovers(client, mail, memory_auth_policy) -> None:
    await client.post("/auth/register", json=_body("burn@example.com"))
    await mail.flush()
    code = mail.last_code("burn@example.com")
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        await client.post(
            "/auth/register/verify",
            json={"email": "burn@example.com", "code": wrong, "password": PASSWORD},
        )
    r = await client.post(
        "/auth/register/verify",
        json={"email": "burn@example.com", "code": code, "password": PASSWORD},
    )
    assert r.status_code == 400  # burned
    memory_auth_policy.advance(61)
    r = await client.post("/auth/register/resend", json={"email": "burn@example.com"})
    assert r.status_code == 202
    await mail.flush()
    fresh = mail.last_code("burn@example.com")
    r = await client.post(
        "/auth/register/verify",
        json={"email": "burn@example.com", "code": fresh, "password": PASSWORD},
    )
    assert r.status_code == 201, r.text


async def test_signup_records_the_acceptance_ticked_at_register(client, mail) -> None:
    """The consent stored is the form's, stamped when the boxes were ticked — not
    when the code was typed, which is when the account is actually created."""
    from datetime import UTC, datetime

    from app.db import SessionLocal
    from app.models.audit import AuditLog
    from app.models.email_challenge import EmailChallenge
    from app.models.user import User

    email = "consent@example.com"
    policy = (await client.get("/auth/account-policy")).json()
    r = await client.post("/auth/register", json=_body(email))
    assert r.status_code == 202, r.text
    assert await _count_users(email) == 0
    async with SessionLocal() as s:
        ch = (
            await s.execute(select(EmailChallenge).where(EmailChallenge.email == email))
        ).scalar_one()
        submitted_at = datetime.fromisoformat(ch.payload["submitted_at"])
    await mail.flush()
    r = await client.post(
        "/auth/register/verify",
        json={"email": email, "code": mail.last_code(email), "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    async with SessionLocal() as s:
        user = (await s.execute(select(User).where(User.email == email))).scalar_one()
        audit = (
            await s.execute(
                select(AuditLog).where(
                    AuditLog.action == "account_acceptance", AuditLog.actor_id == str(user.id)
                )
            )
        ).scalar_one()
    acceptance = valid_acceptance()
    assert user.terms_version == acceptance["terms_version"]
    assert user.privacy_version == acceptance["privacy_version"]
    assert user.health_consent_version == acceptance["health_consent_version"]
    assert user.age_confirmed_minimum_age == 18
    assert user.age_statement == policy["age_statement"]
    assert user.terms_statement == policy["terms_statement"]
    assert user.health_consent_statement == policy["health_consent_statement"]
    assert audit.resource == str(user.id)
    assert audit.evidence_ids == [str(user.id)] and audit.format_version == 1
    assert audit.family_id is None
    assert audit.retention_class == "security"
    for stamp in (user.age_confirmed_at, user.terms_accepted_at, user.health_data_consent_at):
        assert stamp is not None
        assert (stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)) == submitted_at


async def test_signup_is_refused_when_the_policy_changed_before_the_code(
    client, mail, monkeypatch
) -> None:
    """A policy published after the form was ticked was never shown to this person: no account
    records it as accepted. Terminal (the challenge is spent) and a 400, so clients show it."""
    from app.config import get_settings

    email = "policy@example.com"
    r = await client.post("/auth/register", json=_body(email))
    assert r.status_code == 202, r.text
    await mail.flush()
    code = mail.last_code(email)
    original = get_settings().account_terms_version
    monkeypatch.setattr(get_settings(), "account_terms_version", "2099-01-01")
    r = await client.post(
        "/auth/register/verify", json={"email": email, "code": code, "password": PASSWORD}
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"]["code"] == "account_policy_changed"
    assert await _count_users(email) == 0
    monkeypatch.setattr(get_settings(), "account_terms_version", original)
    r = await client.post(
        "/auth/register/verify", json={"email": email, "code": code, "password": PASSWORD}
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"]["code"] == "code_invalid"
    assert await _count_users(email) == 0


async def test_register_checks_the_policy_before_issuing_a_challenge(client, mail) -> None:
    acceptance = {**valid_acceptance(), "terms_version": "1999-01-01"}
    r = await client.post("/auth/register", json=_body("stale@example.com", acceptance=acceptance))
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "account_policy_changed"
    await mail.flush()
    assert mail.sent == []


async def test_second_register_supersedes_the_first(client, mail, memory_auth_policy) -> None:
    await client.post("/auth/register", json=_body("s@example.com", password="first password 123"))
    await mail.flush()
    first = mail.last_code("s@example.com")
    memory_auth_policy.advance(61)
    await client.post("/auth/register", json=_body("s@example.com", password="second password 456"))
    await mail.flush()
    second = mail.last_code("s@example.com")
    if first != second:
        r = await client.post(
            "/auth/register/verify",
            json={"email": "s@example.com", "code": first, "password": "first password 123"},
        )
        assert r.status_code == 400
    r = await client.post(
        "/auth/register/verify",
        json={"email": "s@example.com", "code": second, "password": "second password 456"},
    )
    assert r.status_code == 201
    r = await client.post(
        "/auth/login", json={"email": "s@example.com", "password": "second password 456"}
    )
    assert r.status_code == 200


def _refuse_mail(monkeypatch) -> None:
    """From here on the relay refuses every message."""
    from app.services.email import EmailSender

    class _Refusing(EmailSender):
        async def send(self, *, to: str, subject: str, text: str) -> None:
            raise OSError("relay refused")

    monkeypatch.setattr("app.services.email.get_email_sender", _Refusing)


@pytest.mark.parametrize("again", ["resend", "register"])
async def test_signup_code_survives_a_new_code_that_was_not_sent(
    client, mail, memory_auth_policy, monkeypatch, again
) -> None:
    email = "kept@example.com"
    await client.post("/auth/register", json=_body(email, password="first password 123"))
    await mail.flush()
    code, password = mail.last_code(email), "first password 123"
    memory_auth_policy.advance(61)
    _refuse_mail(monkeypatch)
    if again == "resend":
        r = await client.post("/auth/register/resend", json={"email": email})
    else:
        password = "second password 456"
        r = await client.post("/auth/register", json=_body(email, password=password))
    assert r.status_code == 202 and r.json() == {"status": "verification_sent"}
    await mail.flush()

    if again == "register":
        # The code proves the inbox only: the newest start's password still decides.
        r = await client.post(
            "/auth/register/verify",
            json={"email": email, "code": code, "password": "first password 123"},
        )
        assert r.status_code == 400 and r.json()["detail"]["code"] == "password_mismatch"
    r = await client.post(
        "/auth/register/verify", json={"email": email, "code": code, "password": password}
    )
    assert r.status_code == 201, r.text


async def test_change_code_survives_a_resend_that_was_not_sent(
    client, mail, memory_auth_policy, monkeypatch
) -> None:
    tok = await _signed_in(client, mail, "keep-change@example.com")
    target = "keep-change-new@example.com"
    r = await client.post(
        "/auth/change-email",
        json={"new_email": target, "current_password": PASSWORD},
        headers=_auth(tok),
    )
    assert r.status_code == 202, r.text
    await mail.flush()
    code = mail.last_code(target)
    memory_auth_policy.advance(61)
    _refuse_mail(monkeypatch)
    r = await client.post("/auth/email/resend", headers=_auth(tok))
    assert r.status_code == 202, r.text
    await mail.flush()
    r = await client.post("/auth/email/confirm", json={"code": code}, headers=_auth(tok))
    assert r.status_code == 204, r.text


async def test_double_verify_creates_one_account(client, mail) -> None:
    await client.post("/auth/register", json=_body("dbl@example.com"))
    await mail.flush()
    code = mail.last_code("dbl@example.com")
    a = await client.post(
        "/auth/register/verify",
        json={"email": "dbl@example.com", "code": code, "password": PASSWORD},
    )
    b = await client.post(
        "/auth/register/verify",
        json={"email": "dbl@example.com", "code": code, "password": PASSWORD},
    )
    assert (a.status_code, b.status_code) == (201, 400)
    assert await _count_users("dbl@example.com") == 1


def _supersede_after_rollback(monkeypatch, challenge_id, *, replace):
    """Move issuance into the window after the failed transaction releases its lock."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.db import SessionLocal
    from app.models.email_challenge import EmailChallenge
    from app.services import email_verification as ev

    rollback = AsyncSession.rollback
    replacements = []
    fired = False

    async def rollback_then_supersede(session):
        nonlocal fired
        failed = not session.is_active
        await rollback(session)
        # Crypto preparation also ends the unlocked preparation read with a rollback.
        # Supersede only the failed unique-email transaction this race models.
        if fired or not failed:
            return
        fired = True
        async with SessionLocal() as other:
            ch = await other.get(EmailChallenge, challenge_id)
            assert ch is not None
            if replace:
                issued = await ev.issue_challenge(
                    other,
                    purpose=ev.ChallengePurpose(ch.purpose),
                    email=ch.email,
                    user_id=ch.user_id,
                    payload=ch.payload,
                )
                replacements.append(issued.challenge.id)
            else:
                await other.delete(ch)
            await other.commit()

    monkeypatch.setattr(AsyncSession, "rollback", rollback_then_supersede)
    return replacements


@pytest.mark.parametrize("after_rollback", ["unchanged", "deleted", "replaced"])
async def test_concurrent_address_claim_consumes_signup_challenge(
    client, mail, monkeypatch, after_rollback
) -> None:
    """A real unique-email conflict after the availability check burns the signup code."""
    from app.api import auth_email
    from app.db import SessionLocal
    from app.models.email_challenge import EmailChallenge
    from app.models.user import User

    email = "race@example.com"
    r = await client.post("/auth/register", json=_body(email))
    assert r.status_code == 202, r.text
    await mail.flush()
    code = mail.last_code(email)

    async def _not_taken(session, email: str) -> bool:
        return False

    monkeypatch.setattr(auth_email, "_email_taken", _not_taken)
    async with SessionLocal() as s:
        ch = (
            await s.execute(select(EmailChallenge).where(EmailChallenge.email == email))
        ).scalar_one()
        challenge_id = ch.id
        s.add(User(email=email, password_hash="x", display_name="Invite signup"))
        await s.commit()

    replacements = []
    if after_rollback != "unchanged":
        replacements = _supersede_after_rollback(
            monkeypatch, challenge_id, replace=after_rollback == "replaced"
        )

    r = await client.post(
        "/auth/register/verify", json={"email": email, "code": code, "password": PASSWORD}
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"]["code"] == "signup_unavailable"
    assert await _count_users(email) == 1
    async with SessionLocal() as s:
        ch = await s.get(EmailChallenge, challenge_id)
        if after_rollback == "unchanged":
            assert ch is not None and ch.consumed_at is not None
            assert ch.payload is None
        elif after_rollback == "deleted":
            assert ch is None
        for replacement_id in replacements:
            replacement = await s.get(EmailChallenge, replacement_id)
            assert replacement is not None and replacement.consumed_at is None
            assert replacement.payload is not None

    if after_rollback != "replaced":
        retry = await client.post(
            "/auth/register/verify", json={"email": email, "code": code, "password": PASSWORD}
        )
        assert retry.status_code == 400, retry.text
        assert retry.json()["detail"]["code"] == "code_invalid"
    assert await _count_users(email) == 1


async def test_demo_address_gets_no_mail(client, mail, monkeypatch) -> None:
    """register for an existing demo account answers 202 and sends nothing."""
    out = await _signup(client, mail, "demo-like@example.com")
    from app.db import SessionLocal
    from app.models.user import User

    async with SessionLocal() as s:
        u = (
            await s.execute(select(User).where(User.email == "demo-like@example.com"))
        ).scalar_one()
        u.is_demo = True
        await s.commit()
    mail.sent.clear()
    r = await client.post("/auth/register", json=_body("demo-like@example.com"))
    assert r.status_code == 202
    await mail.flush()
    assert mail.to("demo-like@example.com") == []
    assert out  # (account existed)


async def test_country_gate_still_runs_first(client, mail, monkeypatch) -> None:
    """A blocked country answers 451 before any lookup or mail (unchanged ordering)."""
    from app.api import auth as auth_api

    async def refuse(session, country):
        return "Not available in your country."

    monkeypatch.setattr(auth_api, "signup_country_refusal", refuse)
    r = await client.post("/auth/register", json=_body("blocked@example.com"))
    assert r.status_code == 451
    await mail.flush()
    assert mail.sent == []


async def test_resend_for_unknown_address_is_a_silent_202(client, mail) -> None:
    r = await client.post("/auth/register/resend", json={"email": "ghost@example.com"})
    assert r.status_code == 202 and r.json() == {"status": "verification_sent"}
    await mail.flush()
    assert mail.sent == []


async def test_off_switch_keeps_instant_signup(client, mail, monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "email_verification", False)
    r = await client.post("/auth/register", json=_body("off@example.com"))
    assert r.status_code == 201 and r.json()["access_token"]
    r2 = await client.post("/auth/register", json=_body("off@example.com"))
    assert r2.status_code == 409
    me = (await client.get("/me", headers=_auth(r.json()["access_token"]))).json()
    assert me["email_status"] == "unchecked"
    r3 = await client.post(
        "/auth/register/verify",
        json={"email": "off@example.com", "code": "123456", "password": PASSWORD},
    )
    assert r3.status_code == 404
    assert r3.json()["detail"]["code"] == "verification_disabled"


async def _signed_in(client, mail, email: str) -> str:
    return (await _signup(client, mail, email))["access_token"]


async def test_change_is_identical_for_free_and_taken_targets(
    client, mail, memory_auth_policy
) -> None:
    tok = await _signed_in(client, mail, "me@example.com")
    await _signup(client, mail, "other@example.com")
    memory_auth_policy.advance(61)
    mail.sent.clear()
    free = await client.post(
        "/auth/change-email",
        json={"new_email": "free@example.com", "current_password": PASSWORD},
        headers=_auth(tok),
    )
    free_me = await client.get("/me", headers=_auth(tok))
    taken = await client.post(
        "/auth/change-email",
        json={"new_email": "other@example.com", "current_password": PASSWORD},
        headers=_auth(tok),
    )
    taken_me = await client.get("/me", headers=_auth(tok))
    assert free.status_code == taken.status_code == 202
    assert free.json() == {"status": "verification_sent", "pending_email": "free@example.com"}
    assert taken.json() == {"status": "verification_sent", "pending_email": "other@example.com"}
    assert free_me.status_code == taken_me.status_code == 200
    free_state = free_me.json()
    taken_state = taken_me.json()
    assert free_state.pop("pending_email") == "free@example.com"
    assert taken_state.pop("pending_email") == "other@example.com"
    assert free_state == taken_state
    await mail.flush()
    assert mail.to("other@example.com")[-1]["subject"] == "DossierMD sign-in email request"


async def test_confirm_switches_verifies_bumps_and_notifies(client, mail) -> None:
    tok = await _signed_in(client, mail, "old@example.com")
    await client.post(
        "/auth/change-email",
        json={"new_email": "new@example.com", "current_password": PASSWORD},
        headers=_auth(tok),
    )
    me = (await client.get("/me", headers=_auth(tok))).json()
    assert me["email"] == "old@example.com" and me["pending_email"] == "new@example.com"
    await mail.flush()
    r = await client.post(
        "/auth/email/confirm", json={"code": mail.last_code("new@example.com")}, headers=_auth(tok)
    )
    assert r.status_code == 204
    assert (await client.get("/me", headers=_auth(tok))).status_code == 401  # token_version bumped
    r = await client.post("/auth/login", json={"email": "new@example.com", "password": PASSWORD})
    tok2 = r.json()["access_token"]
    me = (await client.get("/me", headers=_auth(tok2))).json()
    assert me["email_status"] == "verified" and me["pending_email"] is None
    await mail.flush()
    assert any("was changed" in m["subject"] for m in mail.to("old@example.com"))


async def test_old_address_still_signs_in_until_confirm(client, mail) -> None:
    tok = await _signed_in(client, mail, "keep@example.com")
    await client.post(
        "/auth/change-email",
        json={"new_email": "pending@example.com", "current_password": PASSWORD},
        headers=_auth(tok),
    )
    r = await client.post("/auth/login", json={"email": "keep@example.com", "password": PASSWORD})
    assert r.status_code == 200


async def test_confirm_wrong_code_is_400(client, mail) -> None:
    tok = await _signed_in(client, mail, "wc@example.com")
    r = await client.post("/auth/email/confirm", json={"code": "123456"}, headers=_auth(tok))
    assert r.status_code == 400 and r.json()["detail"]["code"] == "code_invalid"


async def test_signup_and_change_race_for_one_address(client, mail, memory_auth_policy) -> None:
    tok = await _signed_in(client, mail, "racer@example.com")
    await client.post("/auth/register", json=_body("prize@example.com"))
    memory_auth_policy.advance(61)
    await client.post(
        "/auth/change-email",
        json={"new_email": "prize@example.com", "current_password": PASSWORD},
        headers=_auth(tok),
    )
    await mail.flush()

    # Spawned sends can finish in any order: pick each code by its purpose line, not position.
    def _code_for(phrase: str) -> str:
        m = next(m for m in mail.to("prize@example.com") if phrase in m["text"])
        return m["subject"][-6:]

    signup_code = _code_for("finish creating your DossierMD account")
    change_code = _code_for("confirm your new DossierMD sign-in email")
    r1 = await client.post(
        "/auth/register/verify",
        json={"email": "prize@example.com", "code": signup_code, "password": PASSWORD},
    )
    assert r1.status_code == 201
    r2 = await client.post("/auth/email/confirm", json={"code": change_code}, headers=_auth(tok))
    assert r2.status_code == 400 and r2.json()["detail"]["code"] == "email_unavailable"
    assert await _count_users("prize@example.com") == 1


async def test_new_change_supersedes_pending_one(client, mail) -> None:
    tok = await _signed_in(client, mail, "sup@example.com")
    for target in ("a1@example.com", "a2@example.com"):
        await client.post(
            "/auth/change-email",
            json={"new_email": target, "current_password": PASSWORD},
            headers=_auth(tok),
        )
    me = (await client.get("/me", headers=_auth(tok))).json()
    assert me["pending_email"] == "a2@example.com"
    await mail.flush()
    r = await client.post(
        "/auth/email/confirm", json={"code": mail.last_code("a1@example.com")}, headers=_auth(tok)
    )
    assert r.status_code == 400


async def test_reverify_when_switched_on_later(
    client, mail, monkeypatch, memory_auth_policy
) -> None:
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "email_verification", False)
    tok = (await client.post("/auth/register", json=_body("late@example.com"))).json()[
        "access_token"
    ]
    monkeypatch.setattr(get_settings(), "email_verification", True)
    me = (await client.get("/me", headers=_auth(tok))).json()
    assert me["email_status"] == "unverified"
    assert (await client.post("/auth/email/verify", headers=_auth(tok))).status_code == 202
    await mail.flush()
    r = await client.post(
        "/auth/email/confirm", json={"code": mail.last_code("late@example.com")}, headers=_auth(tok)
    )
    assert r.status_code == 204
    me = (await client.get("/me", headers=_auth(tok))).json()  # verify does NOT bump tv
    assert me["email_status"] == "verified"
    memory_auth_policy.advance(61)
    again = await client.post("/auth/email/verify", headers=_auth(tok))
    assert again.status_code == 409 and again.json()["detail"]["code"] == "already_verified"


async def test_off_switch_change_is_immediate_and_unverified(client, mail, monkeypatch) -> None:
    from app.config import get_settings

    tok = await _signed_in(client, mail, "offchg@example.com")
    monkeypatch.setattr(get_settings(), "email_verification", False)
    r = await client.post(
        "/auth/change-email",
        json={"new_email": "offnew@example.com", "current_password": PASSWORD},
        headers=_auth(tok),
    )
    assert r.status_code == 204
    r = await client.post("/auth/login", json={"email": "offnew@example.com", "password": PASSWORD})
    me = (await client.get("/me", headers=_auth(r.json()["access_token"]))).json()
    assert me["email_status"] == "unchecked"


@pytest.mark.parametrize("after_rollback", ["unchanged", "deleted", "replaced"])
async def test_concurrent_address_claim_consumes_change_challenge(
    client, mail, monkeypatch, after_rollback
) -> None:
    """A real unique-email conflict after the pre-check leaves the original login intact."""
    from app.api import auth_email
    from app.db import SessionLocal
    from app.models.email_challenge import EmailChallenge
    from app.models.user import User

    tok = await _signed_in(client, mail, "change-racer@example.com")
    target = "change-prize@example.com"
    r = await client.post(
        "/auth/change-email",
        json={"new_email": target, "current_password": PASSWORD},
        headers=_auth(tok),
    )
    assert r.status_code == 202, r.text
    await mail.flush()
    code = mail.last_code(target)
    mail.sent.clear()

    async def _not_taken(session, email: str, *, exclude_user_id=None) -> bool:
        return False

    monkeypatch.setattr(auth_email, "_email_taken", _not_taken)
    async with SessionLocal() as s:
        ch = (
            await s.execute(select(EmailChallenge).where(EmailChallenge.email == target))
        ).scalar_one()
        challenge_id = ch.id
        s.add(User(email=target, password_hash="x", display_name="Concurrent signup"))
        await s.commit()

    replacements = []
    if after_rollback != "unchanged":
        replacements = _supersede_after_rollback(
            monkeypatch, challenge_id, replace=after_rollback == "replaced"
        )

    r = await client.post("/auth/email/confirm", json={"code": code}, headers=_auth(tok))
    assert r.status_code == 400, r.text
    assert r.json()["detail"]["code"] == "email_unavailable"
    me = await client.get("/me", headers=_auth(tok))
    assert me.status_code == 200, me.text
    assert me.json()["email"] == "change-racer@example.com"
    assert me.json()["pending_email"] == (target if after_rollback == "replaced" else None)
    assert await _count_users(target) == 1
    async with SessionLocal() as s:
        ch = await s.get(EmailChallenge, challenge_id)
        if after_rollback == "unchanged":
            assert ch is not None and ch.consumed_at is not None
        elif after_rollback == "deleted":
            assert ch is None
        for replacement_id in replacements:
            replacement = await s.get(EmailChallenge, replacement_id)
            assert replacement is not None and replacement.consumed_at is None

    if after_rollback != "replaced":
        retry = await client.post("/auth/email/confirm", json={"code": code}, headers=_auth(tok))
        assert retry.status_code == 400, retry.text
        assert retry.json()["detail"]["code"] == "code_invalid"
    await mail.flush()
    assert mail.sent == []


async def test_burned_change_code_can_be_resent_and_confirmed(
    client, mail, memory_auth_policy
) -> None:
    tok = await _signed_in(client, mail, "resend-old@example.com")
    r = await client.post(
        "/auth/change-email",
        json={"new_email": "resend-new@example.com", "current_password": PASSWORD},
        headers=_auth(tok),
    )
    assert r.status_code == 202, r.text
    await mail.flush()
    code = mail.last_code("resend-new@example.com")
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        r = await client.post("/auth/email/confirm", json={"code": wrong}, headers=_auth(tok))
        assert r.status_code == 400 and r.json()["detail"]["code"] == "code_invalid"
    r = await client.post("/auth/email/confirm", json={"code": code}, headers=_auth(tok))
    assert r.status_code == 400
    memory_auth_policy.advance(61)
    r = await client.post("/auth/email/resend", headers=_auth(tok))
    assert r.status_code == 202 and r.json() == {"status": "verification_sent"}
    await mail.flush()
    fresh = mail.last_code("resend-new@example.com")
    r = await client.post("/auth/email/confirm", json={"code": fresh}, headers=_auth(tok))
    assert r.status_code == 204, r.text


async def test_user_resend_without_pending_challenge_is_silent(client, mail) -> None:
    tok = await _signed_in(client, mail, "no-pending@example.com")
    mail.sent.clear()
    r = await client.post("/auth/email/resend", headers=_auth(tok))
    assert r.status_code == 202 and r.json() == {"status": "verification_sent"}
    await mail.flush()
    assert mail.sent == []


@pytest.mark.parametrize("initially_taken", [True, False])
async def test_change_resend_to_taken_target_rotates_without_sending_code(
    client, mail, initially_taken, memory_auth_policy
) -> None:
    from app.db import SessionLocal
    from app.models.email_challenge import EmailChallenge

    tok = await _signed_in(client, mail, "taken-resend-owner@example.com")
    target = "taken-resend-target@example.com"
    if initially_taken:
        await _signup(client, mail, target)
    memory_auth_policy.advance(61)
    mail.sent.clear()
    r = await client.post(
        "/auth/change-email",
        json={"new_email": target, "current_password": PASSWORD},
        headers=_auth(tok),
    )
    assert r.status_code == 202, r.text
    await mail.flush()
    if not initially_taken:
        assert mail.last_code(target)
        memory_auth_policy.advance(61)
        await _signup(client, mail, target)
        mail.sent.clear()

    async with SessionLocal() as s:
        ch = (
            await s.execute(
                select(EmailChallenge).where(
                    EmailChallenge.email == target,
                    EmailChallenge.purpose == "change",
                    EmailChallenge.consumed_at.is_(None),
                )
            )
        ).scalar_one()
        challenge_id, old_link_hash = ch.id, ch.link_hash

    memory_auth_policy.advance(61)
    r = await client.post("/auth/email/resend", headers=_auth(tok))
    assert r.status_code == 202 and r.json() == {"status": "verification_sent"}
    await mail.flush()
    target_mail = mail.to(target)
    assert sum(m["subject"] == "DossierMD sign-in email request" for m in target_mail) == (
        2 if initially_taken else 1
    )
    assert not any(m["subject"].startswith("Your DossierMD code") for m in target_mail)
    me = await client.get("/me", headers=_auth(tok))
    assert me.status_code == 200 and me.json()["pending_email"] == target
    async with SessionLocal() as s:
        ch = await s.get(EmailChallenge, challenge_id)
        assert ch is not None and ch.consumed_at is None
        assert ch.link_hash != old_link_hash


@pytest.mark.parametrize("purpose", ["verify", "change"])
async def test_off_switch_change_discards_old_user_challenge(
    client, mail, monkeypatch, purpose
) -> None:
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models.email_challenge import EmailChallenge

    old_email = "stale-code-old@example.com"
    new_email = "stale-code-new@example.com"
    monkeypatch.setattr(get_settings(), "email_verification", False)
    r = await client.post("/auth/register", json=_body(old_email))
    assert r.status_code == 201, r.text
    tok = r.json()["access_token"]
    monkeypatch.setattr(get_settings(), "email_verification", True)
    if purpose == "verify":
        r = await client.post("/auth/email/verify", headers=_auth(tok))
        code_email = old_email
    else:
        code_email = "stale-code-pending@example.com"
        r = await client.post(
            "/auth/change-email",
            json={"new_email": code_email, "current_password": PASSWORD},
            headers=_auth(tok),
        )
    assert r.status_code == 202, r.text
    await mail.flush()
    old_code = mail.last_code(code_email)
    async with SessionLocal() as s:
        ch = (
            await s.execute(
                select(EmailChallenge).where(
                    EmailChallenge.email == code_email,
                    EmailChallenge.purpose == purpose,
                    EmailChallenge.consumed_at.is_(None),
                )
            )
        ).scalar_one()
        challenge_id = ch.id

    monkeypatch.setattr(get_settings(), "email_verification", False)
    r = await client.post(
        "/auth/change-email",
        json={"new_email": new_email, "current_password": PASSWORD},
        headers=_auth(tok),
    )
    assert r.status_code == 204, r.text
    async with SessionLocal() as s:
        assert await s.get(EmailChallenge, challenge_id) is None
    r = await client.post("/auth/login", json={"email": new_email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    tok = r.json()["access_token"]
    monkeypatch.setattr(get_settings(), "email_verification", True)
    r = await client.post("/auth/email/confirm", json={"code": old_code}, headers=_auth(tok))
    assert r.status_code == 400 and r.json()["detail"]["code"] == "code_invalid"
    me = await client.get("/me", headers=_auth(tok))
    assert me.status_code == 200, me.text
    assert me.json()["email"] == new_email
    assert me.json()["email_status"] == "unverified"
    assert me.json()["pending_email"] is None


@pytest.mark.parametrize(
    ("current_email", "expected_status"),
    [("mismatch-new@example.com", 400), ("MISMATCH-OLD@EXAMPLE.COM", 204)],
)
async def test_verify_code_is_bound_to_current_address_case_insensitively(
    client, mail, monkeypatch, current_email, expected_status
) -> None:
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models.email_challenge import EmailChallenge
    from app.models.user import User

    old_email = "mismatch-old@example.com"
    monkeypatch.setattr(get_settings(), "email_verification", False)
    r = await client.post("/auth/register", json=_body(old_email))
    assert r.status_code == 201, r.text
    tok = r.json()["access_token"]
    monkeypatch.setattr(get_settings(), "email_verification", True)
    r = await client.post("/auth/email/verify", headers=_auth(tok))
    assert r.status_code == 202, r.text
    await mail.flush()
    code = mail.last_code(old_email)
    async with SessionLocal() as s:
        user = (await s.execute(select(User).where(User.email == old_email))).scalar_one()
        ch = (
            await s.execute(
                select(EmailChallenge).where(
                    EmailChallenge.user_id == user.id, EmailChallenge.consumed_at.is_(None)
                )
            )
        ).scalar_one()
        challenge_id = ch.id
        user.email = current_email
        await s.commit()

    r = await client.post("/auth/email/confirm", json={"code": code}, headers=_auth(tok))
    assert r.status_code == expected_status, r.text
    if expected_status == 400:
        assert r.json()["detail"]["code"] == "code_invalid"
    me = await client.get("/me", headers=_auth(tok))
    assert me.status_code == 200, me.text
    assert me.json()["email"].lower() == current_email.lower()
    assert me.json()["email_status"] == ("unverified" if expected_status == 400 else "verified")
    async with SessionLocal() as s:
        ch = await s.get(EmailChallenge, challenge_id)
        assert ch is not None and ch.consumed_at is not None


@pytest.mark.parametrize("endpoint", ["verify", "confirm", "resend"])
async def test_user_verification_endpoints_are_disabled_off_switch(
    client, mail, monkeypatch, endpoint
) -> None:
    from app.config import get_settings

    tok = await _signed_in(client, mail, "disabled@example.com")
    monkeypatch.setattr(get_settings(), "email_verification", False)
    kwargs = {"json": {"code": "123456"}} if endpoint == "confirm" else {}
    r = await client.post(f"/auth/email/{endpoint}", headers=_auth(tok), **kwargs)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "verification_disabled"


@pytest.mark.parametrize("enabled", [True, False])
async def test_change_rate_limit_precedes_password_check_in_both_modes(
    client, mail, monkeypatch, enabled
) -> None:
    from app.config import get_settings
    from app.deps import get_redis
    from app.main import app

    tok = await _signed_in(client, mail, "throttled@example.com")
    monkeypatch.setattr(get_settings(), "email_verification", enabled)

    class Redis(CountsInWindow):
        def __init__(self):
            self.counts = {}
            self.expiries = {}

        async def incr(self, key):
            self.counts[key] = self.counts.get(key, 0) + 1
            return self.counts[key]

        async def expire(self, key, seconds, *, nx=False):
            if key not in self.counts or (nx and key in self.expiries):
                return False
            self.expiries[key] = seconds
            return True

    redis = Redis()
    app.dependency_overrides[get_redis] = lambda: redis
    for _ in range(5):
        r = await client.post(
            "/auth/change-email",
            json={"new_email": "limited@example.com", "current_password": "wrong"},
            headers=_auth(tok),
        )
        assert r.status_code == 400
    r = await client.post(
        "/auth/change-email",
        json={"new_email": "limited@example.com", "current_password": "wrong"},
        headers=_auth(tok),
    )
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) > 0


async def test_signup_link_returns_session_and_phrase(client, mail) -> None:
    await client.post("/auth/register", json=_body("link@example.com"))
    await mail.flush()
    r = await _verify_link(client, mail.last_link_token("link@example.com"), {"password": PASSWORD})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["purpose"] == "signup" and out["email"] == "link@example.com"
    assert out["access_token"] and out["recovery_code"]
    me = (await client.get("/me", headers=_auth(out["access_token"]))).json()
    assert (me["date_style"], me["time_style"]) == ("auto", "auto")
    assert "no-store" in (r.headers.get("cache-control") or "")


@pytest.mark.parametrize("password_body", [{}, {"password": None}, {"password": ""}])
async def test_signup_link_requires_password_without_consuming_or_counting(
    client, mail, password_body
) -> None:
    from app.db import SessionLocal
    from app.models.email_challenge import EmailChallenge

    email = "link-password@example.com"
    await client.post("/auth/register", json=_body(email))
    await mail.flush()
    token = mail.last_link_token(email)
    r = await _verify_link(client, token, {**password_body})
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == {
        "code": "password_required",
        "message": "Enter the password you chose when you signed up.",
    }
    assert await _count_users(email) == 0
    async with SessionLocal() as s:
        ch = (
            await s.execute(select(EmailChallenge).where(EmailChallenge.email == email))
        ).scalar_one()
        assert ch.consumed_at is None and ch.payload is not None
        assert ch.attempts == 0
    r = await _verify_link(client, token, {"password": PASSWORD})
    assert r.status_code == 200, r.text
    assert r.json()["purpose"] == "signup"
    assert r.json()["access_token"] and r.json()["recovery_code"]
    assert await _count_users(email) == 1


async def test_link_then_code_second_fails(client, mail) -> None:
    await client.post("/auth/register", json=_body("lc@example.com"))
    await mail.flush()
    code, token = mail.last_code("lc@example.com"), mail.last_link_token("lc@example.com")
    assert (await _verify_link(client, token, {"password": PASSWORD})).status_code == 200
    r = await client.post(
        "/auth/register/verify",
        json={"email": "lc@example.com", "code": code, "password": PASSWORD},
    )
    assert r.status_code == 400
    again = await _verify_link(client, token, {"password": PASSWORD})
    assert again.status_code == 404
    assert again.json() == {"detail": {"code": "capability_unavailable"}}
    assert await _count_users("lc@example.com") == 1


@pytest.mark.parametrize("password_body", [{}, {"password": "ignored"}])
async def test_change_link_needs_no_session_or_password(client, mail, password_body) -> None:
    tok = await _signed_in(client, mail, "lo@example.com")
    await client.post(
        "/auth/change-email",
        json={"new_email": "ln@example.com", "current_password": PASSWORD},
        headers=_auth(tok),
    )
    await mail.flush()
    r = await _verify_link(client, mail.last_link_token("ln@example.com"), {**password_body})
    assert r.status_code == 200 and r.json() == {
        "purpose": "change",
        "email": "ln@example.com",
        "access_token": None,
        "refresh_token": None,
        "token_type": None,
        "recovery_code": None,
        "recovery_message": None,
    }
    assert (await client.get("/me", headers=_auth(tok))).status_code == 401


@pytest.mark.parametrize("password_body", [{}, {"password": "ignored"}])
async def test_current_address_link_needs_no_password(
    client, mail, password_body, memory_auth_policy
) -> None:
    email = "verify-link@example.com"
    tok = await _signed_in(client, mail, email)
    await _make_unverified(email)
    memory_auth_policy.advance(61)
    r = await client.post("/auth/email/verify", headers=_auth(tok))
    assert r.status_code == 202, r.text
    await mail.flush()
    r = await _verify_link(client, mail.last_link_token(email), {**password_body})
    assert r.status_code == 200, r.text
    assert r.json()["purpose"] == "verify" and r.json()["email"] == email
    me = await client.get("/me", headers=_auth(tok))
    assert me.status_code == 200 and me.json()["email_status"] == "verified"


async def test_link_for_a_deactivated_user_is_refused(client, mail) -> None:
    tok = await _signed_in(client, mail, "gone@example.com")
    await client.post(
        "/auth/change-email",
        json={"new_email": "gone2@example.com", "current_password": PASSWORD},
        headers=_auth(tok),
    )
    from app.db import SessionLocal
    from app.models.user import User

    async with SessionLocal() as s:
        u = (await s.execute(select(User).where(User.email == "gone@example.com"))).scalar_one()
        u.is_active = False
        await s.commit()
    await mail.flush()
    r = await _verify_link(client, mail.last_link_token("gone2@example.com"), None)
    assert r.status_code == 400


async def test_there_is_no_get_route_that_consumes(client, mail) -> None:
    await client.post("/auth/register", json=_body("get@example.com"))
    await mail.flush()
    token = mail.last_link_token("get@example.com")
    # The retired URL answers the fixed 410 for every method, consuming nothing.
    r = await client.get(f"/auth/email/verify-link?token={token}")
    assert r.status_code == 410
    r = await client.get("/capabilities/verify_email/confirm")
    assert r.status_code == 405
    r = await _verify_link(client, token, {"password": PASSWORD})
    assert r.status_code == 200  # still live: the GET consumed nothing


async def _make_unverified(email: str) -> None:
    from app.db import SessionLocal
    from app.models.user import User

    async with SessionLocal() as s:
        u = (await s.execute(select(User).where(User.email == email))).scalar_one()
        u.email_verified_at = None
        await s.commit()


async def test_superuser_promotion_waits_for_verification(client, mail, monkeypatch) -> None:
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models.user import User

    monkeypatch.setattr(get_settings(), "superuser_emails", ["op@example.com"])
    out = await _signup(client, mail, "op@example.com")
    me = (await client.get("/me", headers=_auth(out["access_token"]))).json()
    assert me["is_superuser"] is True
    monkeypatch.setattr(get_settings(), "superuser_emails", ["op2@example.com"])
    await _signup(client, mail, "op2-pre@example.com")
    async with SessionLocal() as s:
        u = (await s.execute(select(User).where(User.email == "op2-pre@example.com"))).scalar_one()
        u.email = "op2@example.com"
        u.email_verified_at = None
        await s.commit()
    r = await client.post("/auth/login", json={"email": "op2@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    me = (await client.get("/me", headers=_auth(r.json()["access_token"]))).json()
    assert me["is_superuser"] is False

    # Turning verification off does not make an unproven listed address an operator: with it
    # off (and open sign-up) anyone could register that address first.
    monkeypatch.setattr(get_settings(), "email_verification", False)
    r = await client.post("/auth/login", json={"email": "op2@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    me = (await client.get("/me", headers=_auth(r.json()["access_token"]))).json()
    assert me["is_superuser"] is False


async def test_reset_marks_the_address_verified(client, mail, monkeypatch) -> None:
    import re

    await _signup(client, mail, "rs@example.com")
    await _make_unverified("rs@example.com")
    r = await client.post("/auth/request-reset", json={"email": "rs@example.com"})
    assert r.status_code == 204, r.text
    await mail.flush()
    link = next(m for m in reversed(mail.to("rs@example.com")) if "reset" in m["subject"].lower())
    token = re.search(r"/reset[?#]token=([^\s&]+)", link["text"]).group(1)
    r = await client.post(
        "/auth/reset-password", json={"token": token, "new_password": "a brand new password"}
    )
    assert r.status_code == 204, r.text
    assert r.content == b""
    login = await client.post(
        "/auth/login", json={"email": "rs@example.com", "password": "a brand new password"}
    )
    assert login.status_code == 200, login.text
    me = (await client.get("/me", headers=_auth(login.json()["access_token"]))).json()
    assert me["email_status"] == "verified"


@pytest.mark.parametrize("legacy", [True, False])
async def test_reset_for_old_address_does_not_verify_changed_address(
    client, mail, monkeypatch, legacy
) -> None:
    import re

    from app.config import get_settings
    from app.security.tokens import create_token, decode_token

    monkeypatch.setattr(get_settings(), "email_verification", False)
    r = await client.post("/auth/register", json=_body("reset-old@example.com"))
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    r = await client.post("/auth/request-reset", json={"email": "reset-old@example.com"})
    assert r.status_code == 204, r.text
    await mail.flush()
    link = next(
        m for m in reversed(mail.to("reset-old@example.com")) if "reset" in m["subject"].lower()
    )
    reset_token = re.search(r"/reset[?#]token=([^\s&]+)", link["text"]).group(1)
    if legacy:
        # Old JWT semantics are retained; only newly recorded mail is epoch-bound.
        claims = decode_token(reset_token, expected_type="reset")
        reset_token = create_token(
            claims["sub"], "reset", token_version=0, pwf=claims["pwf"], em=claims["em"]
        )
    r = await client.post(
        "/auth/change-email",
        json={"new_email": "reset-new@example.com", "current_password": PASSWORD},
        headers=_auth(token),
    )
    assert r.status_code == 204, r.text
    monkeypatch.setattr(get_settings(), "email_verification", True)
    r = await client.post(
        "/auth/reset-password",
        json={"token": reset_token, "new_password": "a brand new password"},
    )
    assert r.status_code == (204 if legacy else 400), r.text
    if legacy:
        assert r.content == b""
    login = await client.post(
        "/auth/login",
        json={
            "email": "reset-new@example.com",
            "password": "a brand new password" if legacy else PASSWORD,
        },
    )
    assert login.status_code == 200, login.text
    me = await client.get("/me", headers=_auth(login.json()["access_token"]))
    assert me.status_code == 200, me.text
    assert me.json()["email"] == "reset-new@example.com"
    assert me.json()["email_status"] == "unverified"


async def test_reset_without_email_claim_does_not_mark_the_address_verified(client, mail) -> None:
    from datetime import UTC, datetime, timedelta

    import jwt

    from app.api.auth import _pw_fingerprint
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models.user import User

    await _signup(client, mail, "legacy-reset@example.com")
    await _make_unverified("legacy-reset@example.com")
    async with SessionLocal() as s:
        user = (
            await s.execute(select(User).where(User.email == "legacy-reset@example.com"))
        ).scalar_one()
        # Historical reset links predate regional claims, realms and email proof.
        settings = get_settings()
        token = jwt.encode(
            {
                "sub": str(user.id),
                "type": "reset",
                "iat": datetime.now(UTC),
                "exp": datetime.now(UTC) + timedelta(minutes=30),
                "pwf": _pw_fingerprint(user.password_hash),
            },
            settings.jwt_secret.get_secret_value(),
            algorithm="HS256",
        )
    r = await client.post(
        "/auth/reset-password", json={"token": token, "new_password": "a brand new password"}
    )
    assert r.status_code == 204, r.text
    assert r.content == b""
    login = await client.post(
        "/auth/login",
        json={"email": "legacy-reset@example.com", "password": "a brand new password"},
    )
    assert login.status_code == 200, login.text
    me = await client.get("/me", headers=_auth(login.json()["access_token"]))
    assert me.status_code == 200, me.text
    assert me.json()["email_status"] == "unverified"


async def test_invite_accept_requires_a_trusted_email(client, mail) -> None:
    from datetime import UTC, datetime

    from sqlalchemy import delete

    from app.db import SessionLocal
    from app.models.family import Membership
    from app.models.user import User
    from tests.test_invite_endpoints_audit import _invite

    inviter = await _signup(client, mail, "inviter@example.com")
    owner = inviter["access_token"]
    unit = (await client.get("/me", headers=_auth(owner))).json()["units"][0]["id"]
    invitation = await _invite(client, owner, unit, "invitee@example.com")
    assert invitation.status_code == 201, invitation.text
    token = invitation.json()["token"]
    invitee = await _signup(client, mail, "invitee@example.com")
    await _make_unverified("invitee@example.com")
    async with SessionLocal() as s:
        u = (await s.execute(select(User).where(User.email == "invitee@example.com"))).scalar_one()
        # A membership-free account can join; signup's personal unit would bar a second unit.
        await s.execute(delete(Membership).where(Membership.user_id == u.id))
        await s.commit()

    mismatch = await invite_accept(client, token, headers=_auth(owner))
    assert mismatch.status_code == 409
    assert mismatch.json()["detail"]["code"] == "inbox_proof_required"
    r = await invite_accept(client, token, headers=_auth(invitee["access_token"]))
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "email_unverified"
    assert r.json()["detail"]["message"] == (
        "Confirm your email to accept this invitation. Reload this page to get a code."
    )
    assert (await client.get("/me", headers=_auth(invitee["access_token"]))).status_code == 200
    async with SessionLocal() as s:
        u = (await s.execute(select(User).where(User.email == "invitee@example.com"))).scalar_one()
        u.email_verified_at = datetime.now(UTC)
        await s.commit()
    r = await complete_invite_accept(
        client, mail, body={"token": token}, headers=_auth(invitee["access_token"])
    )
    assert r.status_code == 200, r.text
    assert r.json()["id"] == unit


@pytest.mark.parametrize("kind", ["join", "graduation"])
async def test_invite_signups_are_created_verified_after_inbox_proof(client, mail, kind) -> None:
    from tests.test_invite_endpoints_audit import _add_member, _graduation_invite, _invite

    inviter = await _signup(client, mail, "signup-inviter@example.com")
    owner = inviter["access_token"]
    unit = (await client.get("/me", headers=_auth(owner))).json()["units"][0]["id"]
    if kind == "join":
        invitation = await _invite(client, owner, unit, "signup-invitee@example.com")
        endpoint = "/auth/register-and-accept"
    else:
        person = await _add_member(client, owner, unit, "Graduate")
        invitation = await _graduation_invite(
            client, owner, unit, person["id"], "signup-invitee@example.com"
        )
        endpoint = "/auth/register-and-graduate"
    assert invitation.status_code == 201, invitation.text
    r = await complete_invite_signup(
        client,
        mail,
        path=endpoint,
        body={
            "token": invitation.json()["token"],
            "password": PASSWORD,
            "display_name": "Invitee",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert r.status_code == 201, r.text
    me = await client.get("/me", headers=_auth(r.json()["access_token"]))
    assert me.status_code == 200, me.text
    assert me.json()["email_status"] == "verified"
    assert (me.json()["date_style"], me.json()["time_style"]) == ("auto", "auto")


async def test_invite_signup_promotes_allowlisted_superuser_after_inbox_proof(
    client, mail, monkeypatch
) -> None:
    from app.config import get_settings
    from tests.test_invite_endpoints_audit import _invite

    monkeypatch.setattr(get_settings(), "superuser_emails", ["boss@example.com"])
    inviter = await _signup(client, mail, "operator-inviter@example.com")
    owner = inviter["access_token"]
    unit = (await client.get("/me", headers=_auth(owner))).json()["units"][0]["id"]
    invitation = await _invite(client, owner, unit, "boss@example.com")
    assert invitation.status_code == 201, invitation.text
    r = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "token": invitation.json()["token"],
            "password": PASSWORD,
            "display_name": "Invitee",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert r.status_code == 201, r.text
    me = await client.get("/me", headers=_auth(r.json()["access_token"]))
    assert me.status_code == 200, me.text
    assert me.json()["is_superuser"] is True
    assert me.json()["email_status"] == "verified"

    r = await client.post("/auth/login", json={"email": "boss@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    me = await client.get("/me", headers=_auth(r.json()["access_token"]))
    assert me.status_code == 200, me.text
    assert me.json()["is_superuser"] is True
    assert me.json()["email_status"] == "verified"


@pytest.mark.parametrize("digest, weekday", [("weekly_digest", 6), ("caregiver_digest", 0)])
async def test_digests_skip_unverified_owners(client, mail, monkeypatch, digest, weekday) -> None:
    import datetime
    from types import SimpleNamespace

    from app.config import get_settings
    from app.db import SessionLocal
    from app.models.family import Membership, Role
    from app.models.schedule import EventStatus
    from app.models.user import User
    from app.worker import main as worker
    from tests.test_digest import _family_with

    today = datetime.date.today()
    run_day = today + datetime.timedelta(days=(weekday - today.weekday()) % 7)
    run_at = datetime.datetime.combine(run_day, datetime.time(18), tzinfo=datetime.UTC)

    class DigestClock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return run_at.astimezone(tz) if tz else run_at.replace(tzinfo=None)

    # Both digests import the sender inside the function, beyond the mail fixture's patch.
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    monkeypatch.setattr(worker, "datetime", SimpleNamespace(datetime=DigestClock, UTC=datetime.UTC))
    async with SessionLocal() as s:
        family = await _family_with(s, events=[(-1, EventStatus.scheduled)])
        family.digest_email_enabled = True
        family.caregiver_digest_enabled = True
        owner = User(
            email="digest-owner@example.com",
            password_hash="x",
            display_name="Owner",
            email_verified_at=None,
        )
        s.add(owner)
        await s.flush()
        s.add(Membership(user_id=owner.id, family_id=family.id, role=Role.owner))
        await s.commit()

    run_digest = getattr(worker, digest)
    assert await run_digest({}) == 0
    await mail.flush()
    assert mail.to("digest-owner@example.com") == []
    monkeypatch.setattr(get_settings(), "email_verification", False)
    assert await run_digest({}) == 1
    await mail.flush()
    sent = mail.to("digest-owner@example.com")
    assert len(sent) == 1
    assert sent[0]["subject"] == (
        "What changed this week" if digest == "weekly_digest" else "Your weekly care summary"
    )


@pytest.mark.parametrize("purpose", ["verify", "change", "reset"])
@pytest.mark.parametrize("confirmation", ["code", "link"])
async def test_email_proof_publishes_memberships_and_profile_after_commit(
    client, mail, monkeypatch, purpose, confirmation, memory_auth_policy
):
    import re
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession

    from app import db
    from app.api import auth, auth_email
    from app.models.family import Family, Membership, Role
    from app.models.user import User

    email = "proof-events@example.com"
    registered = await _signup(client, mail, email)
    token = registered["access_token"]
    me = (await client.get("/me", headers=_auth(token))).json()
    uid, fid = uuid.UUID(me["id"]), uuid.UUID(me["units"][0]["id"])
    async with db.SessionLocal() as session:
        user = await session.get(User, uid)
        user.email_verified_at = None
        family = Family(name="Second test family")
        session.add(family)
        await session.flush()
        session.add(Membership(family_id=family.id, user_id=uid, role=Role.viewer))
        await session.commit()
        family_ids = {fid, family.id}
    events = []
    sequence = []
    commit = AsyncSession.commit

    async def record_commit(session):
        await commit(session)
        sequence.append("commit")

    monkeypatch.setattr(AsyncSession, "commit", record_commit)

    async def publish(redis, family_id, resource):
        sequence.append("memberships")
        events.append((family_id, resource))

    profile_events = []

    async def publish_profile(redis, user_id, resource):
        sequence.append("profile")
        profile_events.append((user_id, resource))

    monkeypatch.setattr(auth_email, "publish_change", publish, raising=False)
    monkeypatch.setattr(auth, "publish_change", publish)
    monkeypatch.setattr(auth_email, "publish_user_change", publish_profile, raising=False)
    monkeypatch.setattr(auth, "publish_user_change", publish_profile, raising=False)
    memory_auth_policy.advance(61)
    if purpose == "reset":
        response = await client.post("/auth/request-reset", json={"email": email})
        assert response.status_code == 204, response.text
        await mail.flush()
        link = next(
            m for m in reversed(mail.to(email)) if re.search(r"/reset[?#]token=", m["text"])
        )
        reset_token = re.search(r"/reset[?#]token=([^\s&]+)", link["text"]).group(1)
        sequence.clear()
        response = await client.post(
            "/auth/reset-password",
            json={"token": reset_token, "new_password": "a brand new password"},
        )
    else:
        if purpose == "change":
            email = "changed-proof@example.com"
            response = await client.post(
                "/auth/change-email",
                json={"new_email": email, "current_password": PASSWORD},
                headers=_auth(token),
            )
        else:
            response = await client.post("/auth/email/verify", headers=_auth(token))
        assert response.status_code == 202, response.text
        await mail.flush()
        if confirmation == "code":
            sequence.clear()
            response = await client.post(
                "/auth/email/confirm", json={"code": mail.last_code(email)}, headers=_auth(token)
            )
        else:
            # Opening the link changes nothing; the explicit confirmation is what commits.
            opened = await client.post(
                "/capabilities/open",
                json={"purpose": "verify_email", "token": mail.last_link_token(email)},
            )
            assert opened.status_code == 200, opened.text
            sequence.clear()
            response = await client.post(
                "/capabilities/verify_email/confirm",
                json={},
                headers={"X-Capability-Handle": opened.json()["handle"]},
            )
    assert response.status_code in (200, 204), response.text
    # SQLite's shared connection also sees uncommitted flushes; pin call order directly.
    assert sequence[:4] == ["commit", "memberships", "memberships", "profile"]
    async with db.SessionLocal() as reader:
        proven = await reader.get(User, uid)
        assert proven.email_verified_at is not None
        assert proven.email == email
    assert set(events) == {(family_id, "memberships") for family_id in family_ids}
    assert len(events) == len(family_ids)
    assert profile_events == [(uid, "profile")]


@pytest.mark.parametrize("path", ["off", "code", "link"])
async def test_email_change_locks_memberships_before_updating_user(client, mail, monkeypatch, path):
    from sqlalchemy import event

    from app import db
    from app.config import get_settings

    email = "lock-order@example.com"
    registered = await _signup(client, mail, email)
    headers = _auth(registered["access_token"])
    body = {"new_email": "new-lock-order@example.com", "current_password": PASSWORD}
    if path == "off":
        monkeypatch.setattr(get_settings(), "email_verification", False)
    else:
        started = await client.post("/auth/change-email", json=body, headers=headers)
        assert started.status_code == 202, started.text
        await mail.flush()
    statements = []
    engine = db.SessionLocal.kw["bind"].sync_engine

    def record_statement(conn, cursor, statement, parameters, context, executemany):
        sql = " ".join(statement.lower().split())
        if sql.startswith("select ") and " from memberships " in sql:
            statements.append("memberships")
        elif sql.startswith("update users "):
            statements.append("user-update")

    event.listen(engine, "before_cursor_execute", record_statement)
    try:
        if path == "off":
            response = await client.post("/auth/change-email", json=body, headers=headers)
        elif path == "code":
            response = await client.post(
                "/auth/email/confirm",
                json={"code": mail.last_code(body["new_email"])},
                headers=headers,
            )
        else:
            response = await _verify_link(client, mail.last_link_token(body["new_email"]), None)
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)
    assert response.status_code in (200, 204), response.text
    # SQLite omits FOR UPDATE, but autoflush still exposes the acquisition order.
    assert statements.index("memberships") < statements.index("user-update"), statements


@pytest.mark.parametrize("confirmation", ["code", "link"])
@pytest.mark.parametrize("version", [None, 0, 1])
@pytest.mark.parametrize(
    "candidate,expected", [("harbor lantern", 422), ("velvet kites over seven islands", 201)]
)
async def test_pending_signup_rechecks_every_version_without_spending_challenge(
    client, mail, monkeypatch, confirmation, version, candidate, expected
):
    import hashlib

    from app.db import SessionLocal
    from app.models.email_challenge import EmailChallenge
    from app.security import password_policy
    from app.security.passwords import hash_password_async

    # The candidate was acceptable when issued; emulate a pre-policy stored hash.
    monkeypatch.setattr(password_policy, "common_password_hashes", lambda: frozenset())
    email = "legacy-pending@fiction.example"
    assert (await client.post("/auth/register", json=_body(email))).status_code == 202
    await mail.flush()
    async with SessionLocal() as session:
        challenge = await session.scalar(
            select(EmailChallenge).where(EmailChallenge.email == email)
        )
        assert challenge.payload["password_policy_version"] == 1
        payload = dict(challenge.payload)
        payload["password_hash"] = await hash_password_async(candidate)
        payload.pop("password_policy_version", None)
        if version is not None:
            payload["password_policy_version"] = version
        challenge.payload = payload
        await session.commit()
        challenge_id, attempts = challenge.id, challenge.attempts
    # Current-version pending signup also needs to observe newly added corpus entries.
    monkeypatch.setattr(
        password_policy,
        "common_password_hashes",
        lambda: frozenset({hashlib.sha256(b"harbor lantern").digest()}),
    )
    link = None if confirmation == "code" else mail.last_link_token(email)

    async def confirm(password):  # type: ignore[no-untyped-def]
        if link is not None:
            return await _verify_link(client, link, {"password": password})
        return await client.post(
            "/auth/register/verify",
            json={"email": email, "code": mail.last_code(email), "password": password},
        )

    response = await confirm(candidate)
    assert response.status_code == (
        200 if confirmation == "link" and expected == 201 else expected
    ), response.text
    async with SessionLocal() as session:
        challenge = await session.get(EmailChallenge, challenge_id)
        if expected == 422:
            assert response.json()["detail"]["field"] == "password"
            assert challenge.consumed_at is None and challenge.payload == payload
            assert challenge.attempts == attempts
            assert await _count_users(email) == 0
        else:
            assert challenge.consumed_at is not None and challenge.payload is None
    if expected == 422:
        mismatch = await confirm("a different strong replacement")
        assert mismatch.status_code == 400
        assert mismatch.json()["detail"]["code"] == "password_mismatch"
