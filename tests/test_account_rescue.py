"""Mailed "this wasn't me" links.

Real routes on SQLite.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update

from app import db
from app.models.account_rescue import AccountRescueLink
from app.models.api_key import PersonalAccessToken
from app.models.audit import AuditAction, AuditLog
from app.models.family import Membership
from app.models.passkey import WebauthnCredential
from app.models.password_reset_hold import PasswordResetHold
from app.models.user import User
from app.services import account_rescue as rescue
from tests.account_acceptance import valid_acceptance
from tests.account_takeover_support import (
    NEW_PASSWORD,
    PASSWORD,
    _auth,
    _register,
    account,
    add_passkey,
    enable_totp,
    enforced_mode,  # noqa: F401
    passkey_ids,
    password_login,
    rescue_token_for,
    reset,
    reset_token_for,
)
from tests.invitation_helpers import complete_invite_signup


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


def _passkey_proves(monkeypatch, credential_id: str):
    """Stands in for the WebAuthn ceremony: the assertion is good and made with this passkey."""
    from app.services import passkeys
    from app.services.passkeys import VerifiedStepUpPasskey

    async def verified(session, redis, current, request, family_id, purpose, handle, body):
        assert family_id is None and purpose == "reauth"
        row = await session.scalar(
            select(WebauthnCredential).where(WebauthnCredential.credential_id == credential_id)
        )
        return VerifiedStepUpPasskey(row.id, row.public_key, row.sign_count, row.sign_count + 1)

    monkeypatch.setattr(passkeys, "verify_step_up", verified)


_PASSKEY_PROOF = {"passkey_handle": "h" * 43, "passkey_assertion": {"id": "x"}}

EMAIL = "owner@example.com"
ATTACKER = "attacker@example.com"
DEVICE = "rescue-device-01"
OTHER_DEVICE = "rescue-device-02"


async def _change_email(
    client, token: str, new_email: str = ATTACKER, *, password=PASSWORD, proof=None
):
    reply = await client.post(
        "/auth/change-email",
        headers=_auth(token),
        json={"new_email": new_email, "current_password": password, **(proof or {})},
    )
    assert reply.status_code == 204, reply.text


async def _links() -> list[AccountRescueLink]:
    async with db.SessionLocal() as session:
        return list(await session.scalars(select(AccountRescueLink)))


async def _taken_over(client, mail) -> tuple[dict, str]:
    registered = await _register(client, EMAIL, DEVICE)
    await _change_email(client, registered["access_token"])
    return registered, await rescue_token_for(mail, EMAIL)


async def _no_account(email: str) -> bool:
    async with db.SessionLocal() as session:
        return await session.scalar(select(User.id).where(User.email == email)) is None


async def _redeem(client, token: str):
    return await client.post("/auth/rescue", json={"token": token})


async def _pat(email: str) -> None:
    user = await account(email)
    async with db.SessionLocal() as session:
        family_id = await session.scalar(
            select(Membership.family_id).where(Membership.user_id == user.id)
        )
        session.add(
            PersonalAccessToken(
                user_id=user.id,
                family_id=family_id,
                name="k",
                token_hash="0" * 64,
                last_four="0000",
                scopes=["read"],
            )
        )
        await session.commit()


async def test_old_address_mail_carries_the_link_on_the_unverified_path(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    registered = await _register(client, EMAIL, DEVICE)
    await _change_email(client, registered["access_token"])
    await mail.flush()
    notice = next(m for m in mail.to(EMAIL) if "was changed" in m["subject"])
    assert "undo it within 72 hours: " in notice["text"]
    assert "/secure-account#token=" in notice["text"]
    assert "contact your administrator" not in notice["text"]
    assert "?token" not in notice["text"]


async def test_old_address_mail_carries_the_link_on_the_verified_path(
    client, mail, monkeypatch, verification_on
):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "email_verification", False)
    registered = await _register(client, EMAIL, DEVICE)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    headers = _auth(registered["access_token"])
    started = await client.post(
        "/auth/change-email",
        headers=headers,
        json={"new_email": ATTACKER, "current_password": PASSWORD},
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    confirm = await client.post(
        "/auth/email/confirm", headers=headers, json={"code": mail.last_code(ATTACKER)}
    )
    assert confirm.status_code == 204, confirm.text
    await mail.flush()
    notice = next(m for m in mail.to(EMAIL) if "was changed" in m["subject"])
    assert "/secure-account#token=" in notice["text"]
    assert "contact your administrator" not in notice["text"]
    links = await _links()
    assert [(link.purpose, link.restore_email) for link in links] == [("email_change", EMAIL)]


async def test_undo_restores_the_address_and_kills_every_way_in(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    registered, token = await _taken_over(client, mail)
    await _pat(ATTACKER)
    relogged = await password_login(client, ATTACKER, device=OTHER_DEVICE)
    assert relogged.status_code == 200, relogged.text
    reply = await _redeem(client, token)
    assert reply.status_code == 200, reply.text
    assert reply.json()["outcome"] == "email_restored"
    assert "no-store" in reply.headers["cache-control"]
    user = await account(EMAIL)
    assert user.email_verified_at is not None
    for bearer in (registered["access_token"], relogged.json()["access_token"]):
        assert (await client.get("/me", headers=_auth(bearer))).status_code == 401
    assert (await password_login(client, EMAIL, device=DEVICE)).status_code == 401
    assert (await password_login(client, ATTACKER, device=DEVICE)).status_code == 401
    async with db.SessionLocal() as session:
        pat = await session.scalar(select(PersonalAccessToken))
        audited = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == AuditAction.account_rescued)
        )
    assert pat.revoked_at is not None
    assert audited == 1


async def test_the_address_gets_a_normal_reset_link_afterwards(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    _, token = await _taken_over(client, mail)
    assert (await _redeem(client, token)).status_code == 200
    await mail.flush()
    link = next(m for m in reversed(mail.to(EMAIL)) if "Reset your" in m["subject"])
    assert "/reset" in link["text"]
    from tests.account_takeover_support import RESET_LINK

    assert (await reset(client, RESET_LINK.search(link["text"]).group(1))).status_code == 204
    fresh = await password_login(client, EMAIL, NEW_PASSWORD, device=DEVICE)
    assert fresh.status_code == 200, fresh.text


async def _link(email: str, purpose: str = "new_device", *, age_hours: float = 0) -> str:
    """A live alert link, mailed ``age_hours`` ago. Returns its raw token."""
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == email))
        raw = await rescue.issue_rescue_link(session, user, purpose)
        await session.execute(
            update(AccountRescueLink)
            .where(AccountRescueLink.token_hash == hashlib.sha256(raw.encode()).hexdigest())
            .values(created_at=datetime.now(UTC) - timedelta(hours=age_hours))
        )
        await session.commit()
    return raw


async def _rescued(client, mail, token: str):
    """Redeem, then let the rescue's spawned reset mail land before any other database read:
    the test database is one shared connection, and a read mid-delivery rolls its insert back."""
    reply = await _redeem(client, token)
    await mail.flush()
    return reply


async def _mailed_reset(mail) -> str:
    """The reset link the rescue itself mailed (asking for another races its delivery)."""
    from tests.account_takeover_support import RESET_LINK

    await mail.flush()
    mailed = next(m for m in reversed(mail.to(EMAIL)) if "Reset your" in m["subject"])
    return RESET_LINK.search(mailed["text"]).group(1)


async def test_credentials_added_since_the_alert_go_and_older_ones_stay(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """The sweep follows the link, never a 24-hour clock."""
    await _register(client, EMAIL, DEVICE)
    old = await add_passkey(EMAIL, age_hours=1)  # an hour old, but before the alert: stays
    await add_passkey(EMAIL, age_hours=25)  # replaced below by a 26-hour-old alert's sweep
    await enable_totp(EMAIL, age_hours=25)
    raw = await _link(EMAIL, age_hours=26)
    await add_passkey(EMAIL, age_hours=0.5)
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == EMAIL))
        await session.execute(
            update(WebauthnCredential)
            .where(WebauthnCredential.credential_id == old)
            .values(created_at=datetime.now(UTC) - timedelta(hours=27))
        )
        await session.commit()
    assert (await _rescued(client, mail, raw)).json()["outcome"] == "account_secured"
    assert await passkey_ids(EMAIL) == {old}
    after = await account(EMAIL)
    assert not after.totp_enabled and after.totp_secret is None and after.totp_enabled_at is None
    assert user


async def test_a_fresh_passkey_that_predates_the_alert_stays(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """The owner adds a passkey, then signs in on a phone. An inbox reader pressing the
    phone's alert must not strip it, and the reset that follows stays held."""
    await _register(client, EMAIL, DEVICE)
    mine = await add_passkey(EMAIL, age_hours=0.5)
    raw = await _link(EMAIL, age_hours=0.25)
    assert (await _rescued(client, mail, raw)).json()["outcome"] == "account_secured"
    assert await passkey_ids(EMAIL) == {mine}
    reply = await reset(client, await _mailed_reset(mail))
    assert reply.status_code == 202, reply.text


async def test_a_rescue_that_removes_the_only_factor_holds_the_next_reset(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """The owner signs in on a phone and adds a passkey there; an inbox reader presses
    the phone's alert. The passkey goes (it postdates the alert), so a reset must not apply
    at once, whoever asks for it, until a password is set."""
    await _register(client, EMAIL, DEVICE)
    raw = await _link(EMAIL, age_hours=1)
    await add_passkey(EMAIL, age_hours=0.5)
    assert (await _rescued(client, mail, raw)).json()["outcome"] == "account_secured"
    assert await passkey_ids(EMAIL) == set()
    held = await reset(client, await _mailed_reset(mail))
    assert held.status_code == 202, held.text
    assert (await password_login(client, EMAIL, NEW_PASSWORD, device=DEVICE)).status_code == 401
    from app.services import password_reset_hold as holds

    async with db.SessionLocal() as session:  # any later reset request is held the same way
        user = await session.scalar(select(User).where(User.email == EMAIL))
        assert await holds.needs_reset_hold(session, user)


async def test_a_rescue_that_removes_a_recent_totp_holds_the_next_reset(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    await _register(client, EMAIL, DEVICE)
    raw = await _link(EMAIL, age_hours=1)
    await enable_totp(EMAIL, age_hours=0.5)
    assert (await _rescued(client, mail, raw)).status_code == 200
    assert (await account(EMAIL)).totp_enabled is False
    reply = await reset(client, await _mailed_reset(mail))
    assert reply.status_code == 202, reply.text


async def test_a_rescue_that_removes_nothing_leaves_resets_immediate(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """No factor before, none removed: the documented no-second-factor posture is unchanged."""
    await _register(client, EMAIL, DEVICE)
    raw = await _link(EMAIL, age_hours=1)
    assert (await _rescued(client, mail, raw)).status_code == 200
    reply = await reset(client, await _mailed_reset(mail))
    assert reply.status_code == 204, reply.text


async def test_an_alert_older_than_a_day_still_removes_the_attackers_passkey(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """The attacker signs in (alert N1), adds a passkey an hour later and waits. The owner
    presses N1 26 hours on: the passkey goes, so it can neither sign in nor cancel the reset."""
    await _register(client, EMAIL, DEVICE)
    raw = await _link(EMAIL, age_hours=26)
    attackers = await add_passkey(EMAIL, age_hours=25)
    assert (await _rescued(client, mail, raw)).json()["outcome"] == "account_secured"
    assert attackers not in await passkey_ids(EMAIL)


async def test_a_later_email_change_does_not_shield_the_attackers_passkey(
    client,
    mail,
    monkeypatch,
    enforced_mode,  # noqa: F811
):
    """The owner presses the email-change undo, not the earlier sign-in alert: the sweep still
    reaches back to that alert, since both links prove the same inbox."""
    registered = await _register(client, EMAIL, DEVICE)
    await _link(EMAIL, age_hours=3)
    attackers = await add_passkey(EMAIL, age_hours=2)
    # The attacker confirms the change with the passkey they added.
    _passkey_proves(monkeypatch, attackers)
    await _change_email(client, registered["access_token"], proof=_PASSKEY_PROOF)
    token = await rescue_token_for(mail, EMAIL)
    assert (await _rescued(client, mail, token)).json()["outcome"] == "email_restored"
    assert attackers not in await passkey_ids(EMAIL)


async def test_totp_older_than_a_day_or_undated_stays(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    for email, age in (("older@example.com", 25), ("undated@example.com", None)):
        await _register(client, email, DEVICE)
        await enable_totp(email, age_hours=age)
        async with db.SessionLocal() as session:
            user = await session.scalar(select(User).where(User.email == email))
            raw = await rescue.issue_rescue_link(session, user, "new_device")
            await session.commit()
        assert (await _redeem(client, raw)).status_code == 200
        assert (await account(email)).totp_enabled is True


async def test_totp_enabled_at_follows_the_factor(
    client,
    mail,
):
    from app.security import totp

    registered = await _register(client, EMAIL, DEVICE)
    headers = _auth(registered["access_token"])
    setup = await client.post(
        "/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD}
    )
    assert setup.status_code == 200, setup.text
    code = totp._hotp(setup.json()["secret"], int(datetime.now(UTC).timestamp()) // 30)
    enabled = await client.post(
        "/auth/2fa/enable", headers=headers, json={"current_password": PASSWORD, "code": code}
    )
    assert enabled.status_code == 200, enabled.text
    headers = _auth(enabled.json()["session"]["access_token"])  # the enable ended the old pair
    user = await account(EMAIL)
    assert user.totp_enabled_at is not None
    next_step = int(datetime.now(UTC).timestamp()) // 30 + 1
    disabled = await client.post(
        "/auth/2fa/disable",
        headers=headers,
        json={
            "current_password": PASSWORD,
            "code": totp._hotp(setup.json()["secret"], next_step),
        },
    )
    assert disabled.status_code == 200, disabled.text
    assert (await account(EMAIL)).totp_enabled_at is None


async def test_a_reserved_address_is_taken_at_register(
    client,
    mail,
):
    await _taken_over(client, mail)
    reply = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": EMAIL,
            "password": PASSWORD,
            "display_name": "Squatter",
            "family_name": "U",
            "country": "GB",
        },
    )
    assert reply.status_code == 409


async def test_a_reserved_address_is_silently_refused_at_verified_signup(
    client, mail, monkeypatch, verification_on
):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "email_verification", False)
    await _taken_over(client, mail)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    before = len(mail.to(EMAIL))
    reply = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": EMAIL,
            "password": PASSWORD,
            "display_name": "Squatter",
            "family_name": "U",
            "country": "GB",
        },
    )
    assert reply.status_code == 202, reply.text
    await mail.flush()
    assert len(mail.to(EMAIL)) == before  # no code, and no oracle in the response


async def test_a_pending_signup_cannot_finish_on_a_reserved_address(
    client, mail, monkeypatch, verification_on
):
    """The signup started before the address became reserved."""
    from app.config import get_settings

    signup = {
        "acceptance": valid_acceptance(),
        "email": EMAIL,
        "password": PASSWORD,
        "display_name": "Squatter",
        "family_name": "U",
        "country": "GB",
    }
    assert (await client.post("/auth/register", json=signup)).status_code == 202
    await mail.flush()
    code = mail.last_code(EMAIL)
    async with db.SessionLocal() as session:
        other = User(
            email="elsewhere@example.com", password_hash="x", display_name="X", country="GB"
        )
        session.add(other)
        await session.flush()
        await rescue.issue_rescue_link(session, other, "email_change", restore_email=EMAIL)
        await session.commit()
    monkeypatch.setattr(get_settings(), "email_verification", True)
    reply = await client.post(
        "/auth/register/verify", json={"email": EMAIL, "code": code, "password": PASSWORD}
    )
    assert reply.status_code == 400
    assert reply.json()["detail"]["code"] == "signup_unavailable"


async def test_a_reserved_address_is_taken_at_change_email(
    client,
    mail,
):
    await _taken_over(client, mail)
    other = await _register(client, "bystander@example.com", OTHER_DEVICE)
    reply = await client.post(
        "/auth/change-email",
        headers=_auth(other["access_token"]),
        json={"new_email": EMAIL, "current_password": PASSWORD},
    )
    assert reply.status_code == 409


async def test_the_old_owner_can_simply_go_back(client, mail):
    """The address is reserved for them, so A → B → A is no conflict."""
    registered, _ = await _taken_over(client, mail)
    relogged = await password_login(client, ATTACKER, device=DEVICE)
    assert registered
    await _change_email(client, relogged.json()["access_token"], EMAIL)
    assert (await account(EMAIL)).email == EMAIL


async def test_a_reserved_address_gets_no_code_at_verified_change_email(
    client, mail, monkeypatch, verification_on
):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "email_verification", False)
    await _taken_over(client, mail)
    other = await _register(client, "bystander@example.com", OTHER_DEVICE)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    reply = await client.post(
        "/auth/change-email",
        headers=_auth(other["access_token"]),
        json={"new_email": EMAIL, "current_password": PASSWORD},
    )
    assert reply.status_code == 202, reply.text
    await mail.flush()
    assert not any("Your DossierMD code" in m["subject"] for m in mail.to(EMAIL))


async def test_an_expired_or_consumed_link_reserves_nothing(
    client,
    mail,
):
    await _taken_over(client, mail)
    async with db.SessionLocal() as session:
        assert await rescue.email_reserved(session, EMAIL)
        await session.execute(
            update(AccountRescueLink).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
        assert not await rescue.email_reserved(session, EMAIL)
        await session.execute(
            update(AccountRescueLink).values(
                expires_at=datetime.now(UTC) + timedelta(hours=1), consumed_at=datetime.now(UTC)
            )
        )
        await session.commit()
        assert not await rescue.email_reserved(session, EMAIL)


async def test_a_link_is_single_use(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    _, token = await _taken_over(client, mail)
    assert (await _redeem(client, token)).status_code == 200
    again = await _redeem(client, token)
    assert again.status_code == 400
    assert again.json()["detail"] == {"code": "rescue_invalid", "message": rescue.RESCUE_INVALID}


async def test_an_expired_link_is_refused(
    client,
    mail,
):
    _, token = await _taken_over(client, mail)
    async with db.SessionLocal() as session:
        await session.execute(
            update(AccountRescueLink).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    reply = await _redeem(client, token)
    assert reply.status_code == 400
    assert (await account(ATTACKER)).email == ATTACKER


async def test_an_unknown_token_is_refused_and_hashes_no_password(client, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("KDF ran for an invalid link")

    monkeypatch.setattr(rescue, "hash_password_async", forbidden)
    for token in ("A" * 43, "é" * 43, "", "A" * 4096):
        assert (await _redeem(client, token)).status_code == 400


async def test_other_token_kinds_are_not_rescue_links(
    client,
    mail,
):
    await _register(client, EMAIL, DEVICE)
    reset_token = await reset_token_for(client, mail, EMAIL)
    assert (await _redeem(client, reset_token)).status_code == 400


async def test_a_rescue_link_is_no_reset_link(
    client,
    mail,
):
    _, token = await _taken_over(client, mail)
    reply = await reset(client, token)
    assert reply.status_code == 404, reply.text


async def test_the_link_is_hashed_at_rest(
    client,
    mail,
):
    _, token = await _taken_over(client, mail)
    link = (await _links())[0]
    assert link.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert token not in link.token_hash
    assert link.expires_at - link.created_at == timedelta(hours=rescue.RESCUE_TTL_HOURS)


async def test_the_url_keeps_the_token_out_of_the_query():
    url = rescue.rescue_url("abc")
    assert url.endswith("/secure-account#token=abc") and "?" not in url


async def test_a_new_device_mail_carries_a_link_committed_with_the_sign_in(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    await _register(client, EMAIL, DEVICE)
    assert await _links() == []
    assert (await password_login(client, EMAIL, device=OTHER_DEVICE)).status_code == 200
    await mail.flush()
    notice = next(m for m in mail.to(EMAIL) if "New sign-in" in m["subject"])
    assert "If this wasn't you, secure your account: " in notice["text"]
    token = await rescue_token_for(mail, EMAIL)
    assert [link.purpose for link in await _links()] == ["new_device"]
    assert (await _redeem(client, token)).json()["outcome"] == "account_secured"
    assert (await password_login(client, EMAIL, device=DEVICE)).status_code == 401


async def test_securing_kills_a_pending_email_change(client, mail, monkeypatch, verification_on):
    """Its mailed link needs no session, so it would otherwise outlive the rescue."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "email_verification", False)
    registered = await _register(client, EMAIL, DEVICE)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    started = await client.post(
        "/auth/change-email",
        headers=_auth(registered["access_token"]),
        json={"new_email": ATTACKER, "current_password": PASSWORD},
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    link = mail.last_link_token(ATTACKER)
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == EMAIL))
        raw = await rescue.issue_rescue_link(session, user, "new_device")
        await session.commit()
    assert (await _redeem(client, raw)).json()["outcome"] == "account_secured"
    # The discarded change link no longer opens (the uniform capability refusal).
    reply = await _verify_link(client, link, None)
    assert reply.status_code == 404, reply.text
    assert reply.json() == {"detail": {"code": "capability_unavailable"}}
    assert (await account(EMAIL)).email == EMAIL


async def test_a_reserved_address_cannot_finish_an_invitation(client, mail):
    """Invitation account creation is a free-address decision too."""
    owner = await _register(client, "inviter@example.com", OTHER_DEVICE)
    headers = _auth(owner["access_token"])
    fid = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    invite = await client.post(
        f"/units/{fid}/invitations", headers=headers, json={"email": EMAIL, "role": "member"}
    )
    assert invite.status_code == 201, invite.text
    await _taken_over(client, mail)
    reply = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "token": invite.json()["token"],
            "password": PASSWORD,
            "display_name": "Invitee",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert reply.status_code == 409, reply.text
    assert await _no_account(EMAIL)


async def test_a_known_device_mints_no_link(
    client,
    mail,
):
    await _register(client, EMAIL, DEVICE)
    assert (await password_login(client, EMAIL, device=DEVICE)).status_code == 200
    assert await _links() == []


async def test_a_redeemed_link_retires_the_links_after_it(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """A→B→C leaves a link for B in the attacker's own mailbox. The owner's undo must kill it,
    or the attacker takes the address straight back."""
    registered, owner_token = await _taken_over(client, mail)
    relogged = await password_login(client, ATTACKER, device=OTHER_DEVICE)
    await _change_email(client, relogged.json()["access_token"], "third@example.com")
    attacker_token = await rescue_token_for(mail, ATTACKER)
    assert registered
    assert (await _redeem(client, owner_token)).json()["outcome"] == "email_restored"
    assert (await _redeem(client, attacker_token)).status_code == 400
    assert (await account(EMAIL)).email == EMAIL


async def test_a_later_link_never_kills_the_owners_earlier_one(
    client,
    mail,
):
    _, owner_token = await _taken_over(client, mail)
    relogged = await password_login(client, ATTACKER, device=OTHER_DEVICE)
    await _change_email(client, relogged.json()["access_token"], "third@example.com")
    attacker_token = await rescue_token_for(mail, ATTACKER)
    assert (await _redeem(client, attacker_token)).json()["outcome"] == "email_restored"
    assert (await _redeem(client, owner_token)).json()["outcome"] == "email_restored"
    assert (await account(EMAIL)).email == EMAIL


async def _attacker_signs_in_then_moves_the_address(client, mail) -> str:
    """The attacker has the password: a new-device sign-in mails the owner a link, then the
    attacker changes the address. Returns the OLDER link, the new-device one."""
    await _register(client, EMAIL, DEVICE)
    attacker = await password_login(client, EMAIL, device=OTHER_DEVICE)
    assert attacker.status_code == 200, attacker.text
    device_token = await rescue_token_for(mail, EMAIL)
    await _change_email(client, attacker.json()["access_token"])
    return device_token


async def test_an_older_device_link_puts_the_address_back(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """Redeeming the new-device link must not leave the attacker's address in place, retire the
    owner's undo link, and mail the reset link to the attacker."""
    device_token = await _attacker_signs_in_then_moves_the_address(client, mail)
    reply = await _redeem(client, device_token)
    assert reply.status_code == 200, reply.text
    assert reply.json()["outcome"] == "email_restored"
    user = await account(EMAIL)
    assert user.email_verified_at is not None
    assert await _no_account(ATTACKER)
    await mail.flush()
    assert any("Reset your" in m["subject"] for m in mail.to(EMAIL))
    assert not any("Reset your" in m["subject"] for m in mail.to(ATTACKER))


async def test_a_device_link_restores_the_address_it_was_mailed_to_across_a_chain(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """A→B→C: the owner proved A, so A comes back, never B (the attacker's first hop)."""
    device_token = await _attacker_signs_in_then_moves_the_address(client, mail)
    relogged = await password_login(client, ATTACKER, device=OTHER_DEVICE)
    await _change_email(client, relogged.json()["access_token"], "third@example.com")
    attacker_token = await rescue_token_for(mail, ATTACKER)
    assert (await _redeem(client, device_token)).json()["outcome"] == "email_restored"
    assert (await account(EMAIL)).email == EMAIL
    assert (await _redeem(client, attacker_token)).status_code == 400
    assert (await account(EMAIL)).email == EMAIL


async def test_a_device_link_ignores_address_changes_made_before_it(
    client,
    mail,
):
    """Boundary guard (passes before and after the fix): a change BEFORE the link was mailed
    is not undone, because the link went to the address the account already had."""
    registered = await _register(client, EMAIL, DEVICE)
    await _change_email(client, registered["access_token"], "moved@example.com")
    moved = await password_login(client, "moved@example.com", device=OTHER_DEVICE)
    assert moved.status_code == 200, moved.text
    device_token = await rescue_token_for(mail, "moved@example.com")
    assert (await _redeem(client, device_token)).json()["outcome"] == "account_secured"
    assert (await account("moved@example.com")).email == "moved@example.com"


async def test_a_rescue_retires_the_recovery_phrase_its_login_holds(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """A phrase minted while the attacker was signed in must not reset the password afterwards."""
    from uuid import UUID

    from app.models.family_key import FamilyKey

    registered = await _register(client, EMAIL, DEVICE)
    headers = _auth(registered["access_token"])
    fid = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    raw = await _link(EMAIL, age_hours=1)
    minted = await client.post(
        f"/units/{fid}/recovery-phrase", headers=headers, json={"password": PASSWORD}
    )
    assert minted.status_code == 200, minted.text
    phrase = minted.json()["recovery_phrase"]
    assert (await _redeem(client, raw)).json()["outcome"] == "account_secured"
    async with db.SessionLocal() as session:
        holder = await session.scalar(
            select(FamilyKey.recovery_holder_user_id).where(FamilyKey.family_id == UUID(fid))
        )
    assert holder is None
    await mail.flush()
    assert any("Replace your DossierMD recovery phrase" in m["subject"] for m in mail.to(EMAIL))
    reply = await client.post(
        "/auth/recover-account",
        json={"email": EMAIL, "recovery_code": phrase, "new_password": NEW_PASSWORD},
    )
    assert reply.status_code == 400, reply.text


async def test_a_phrase_from_before_the_alert_keeps_recovery_on(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """Clearing the owner's own holder turned recovery off for them, not the attacker."""
    from uuid import UUID

    from app.models.family_key import FamilyKey

    registered = await _register(client, EMAIL, DEVICE)
    fid = (await client.get("/me", headers=_auth(registered["access_token"]))).json()["units"][0][
        "id"
    ]
    async with db.SessionLocal() as session:
        await session.execute(
            update(FamilyKey)
            .where(FamilyKey.family_id == UUID(fid))
            .values(updated_at=datetime.now(UTC) - timedelta(hours=2))
        )
        await session.commit()
    raw = await _link(EMAIL, age_hours=1)
    assert (await _redeem(client, raw)).json()["outcome"] == "account_secured"
    async with db.SessionLocal() as session:
        holder = await session.scalar(
            select(FamilyKey.recovery_holder_user_id).where(FamilyKey.family_id == UUID(fid))
        )
    assert holder == (await account(EMAIL)).id


async def test_a_taken_address_rolls_back(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """The race ``email_reserved`` should prevent: the link survives and nothing changed."""
    _, token = await _taken_over(client, mail)
    before = await account(ATTACKER)
    async with db.SessionLocal() as session:
        session.add(User(email=EMAIL, password_hash="x", display_name="Racer", country="GB"))
        await session.commit()
    reply = await _redeem(client, token)
    assert reply.status_code == 409
    assert reply.json()["detail"]["code"] == "rescue_email_taken"
    after = await account(ATTACKER)
    assert after.password_hash == before.password_hash
    assert after.token_version == before.token_version
    assert (await _links())[0].consumed_at is None


async def test_rescue_never_bypasses_the_hold(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """Securing a passkey-only account leaves an old passkey, so its mailed reset is held."""
    registered = await _register(client, EMAIL, DEVICE)
    await add_passkey(EMAIL, age_hours=48)
    assert registered
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == EMAIL))
        raw = await rescue.issue_rescue_link(session, user, "new_device")
        await session.commit()
    assert (await _redeem(client, raw)).json()["outcome"] == "account_secured"
    await mail.flush()
    link = next(m for m in reversed(mail.to(EMAIL)) if "Reset your" in m["subject"])
    from tests.account_takeover_support import RESET_LINK

    reply = await reset(client, RESET_LINK.search(link["text"]).group(1))
    assert reply.status_code == 202, reply.text


async def test_securing_deletes_a_waiting_hold(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    await _register(client, EMAIL, DEVICE)
    await add_passkey(EMAIL, age_hours=48)
    assert (await reset(client, await reset_token_for(client, mail, EMAIL))).status_code == 202
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == EMAIL))
        raw = await rescue.issue_rescue_link(session, user, "new_device")
        await session.commit()
    assert (await _redeem(client, raw)).status_code == 200
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(PasswordResetHold)) == 0


async def test_the_daily_prune_keeps_a_week_past_expiry(
    client,
    mail,
):
    from app.services.retention import run_retention_sweep

    await _taken_over(client, mail)
    now = datetime.now(UTC)
    async with db.SessionLocal() as session:
        await session.execute(
            update(AccountRescueLink).values(expires_at=now - timedelta(days=6, hours=23))
        )
        await session.commit()
        assert (await run_retention_sweep(now=now))["account_rescue_links"] == 0
        await session.execute(
            update(AccountRescueLink).values(expires_at=now - timedelta(days=7, hours=1))
        )
        await session.commit()
        assert (await run_retention_sweep(now=now))["account_rescue_links"] == 1
    assert await _links() == []


async def _pending_change(client, mail, monkeypatch) -> tuple[dict, str]:
    """Verification on: an email change to ATTACKER is waiting for its mailed link."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "email_verification", False)
    registered = await _register(client, EMAIL, DEVICE)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    started = await client.post(
        "/auth/change-email",
        headers=_auth(registered["access_token"]),
        json={"new_email": ATTACKER, "current_password": PASSWORD},
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    return registered, mail.last_link_token(ATTACKER)


async def test_a_password_change_ends_a_pending_email_change(
    client,
    mail,
    monkeypatch,
    verification_on,
    enforced_mode,  # noqa: F811
):
    """Changing the password must stop an email change the attacker
    started, or its session-less link takes the address later."""
    registered, link = await _pending_change(client, mail, monkeypatch)
    changed = await client.post(
        "/auth/change-password",
        headers=_auth(registered["access_token"]),
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert changed.status_code == 200, changed.text
    # The discarded change link no longer opens (the uniform capability refusal).
    reply = await _verify_link(client, link, None)
    assert reply.status_code == 404, reply.text
    assert reply.json() == {"detail": {"code": "capability_unavailable"}}
    assert (await account(EMAIL)).email == EMAIL


async def test_signing_out_everywhere_ends_a_pending_email_change(
    client,
    mail,
    monkeypatch,
    verification_on,
    enforced_mode,  # noqa: F811
):
    registered, link = await _pending_change(client, mail, monkeypatch)
    out = await client.post("/me/devices/revoke-all", headers=_auth(registered["access_token"]))
    assert out.status_code == 204, out.text
    # The discarded change link no longer opens (the uniform capability refusal).
    reply = await _verify_link(client, link, None)
    assert reply.status_code == 404, reply.text
    assert reply.json() == {"detail": {"code": "capability_unavailable"}}
    assert (await account(EMAIL)).email == EMAIL


async def test_an_email_change_is_bound_to_the_credentials_it_started_under(
    client, mail, monkeypatch, verification_on
):
    """Even a credential change that forgets to discard the challenge voids it."""
    _, link = await _pending_change(client, mail, monkeypatch)
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == EMAIL))
        user.token_version += 1
        await session.commit()
    # The link still opens (its challenge is live) but the confirmation is refused.
    reply = await _verify_link(client, link, None)
    assert reply.status_code == 400, reply.text
    assert reply.json()["detail"]["code"] == "code_invalid"
    assert (await account(EMAIL)).email == EMAIL


async def test_a_rescue_ends_what_was_shared_since_the_alert(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """An attacker holding the password invites their own address and
    asks another family to connect. Securing the account ends both, and only what was made
    after the alert: an invitation the owner sent earlier still works."""
    from uuid import UUID

    from app.models.connection import ConnectionStatus, UnitConnection
    from app.models.connection_code import ConnectionCode
    from app.models.family import Invitation, InvitationStatus

    registered = await _register(client, EMAIL, DEVICE)
    fid = UUID(
        (await client.get("/me", headers=_auth(registered["access_token"]))).json()["units"][0][
            "id"
        ]
    )
    other = await _register(client, "neighbour@example.com", OTHER_DEVICE)
    other_fid = UUID(
        (await client.get("/me", headers=_auth(other["access_token"]))).json()["units"][0]["id"]
    )
    raw = await _link(EMAIL, age_hours=1)
    owner = await account(EMAIL)
    now = datetime.now(UTC)
    async with db.SessionLocal() as session:
        mine = Invitation(
            family_id=fid,
            invited_by_user_id=owner.id,
            email="sister@example.com",
            token="a" * 64,
            expires_at=now + timedelta(days=7),
            created_at=now - timedelta(hours=2),
        )
        theirs = Invitation(
            family_id=fid,
            invited_by_user_id=owner.id,
            email="attacker@example.com",
            token="b" * 64,
            expires_at=now + timedelta(days=7),
        )
        code = ConnectionCode(
            family_id=fid,
            token_hash="c" * 64,
            created_by_user_id=owner.id,
            created_at=now,
            expires_at=now + timedelta(days=30),
        )
        request = UnitConnection(
            requester_family_id=fid,
            addressee_family_id=other_fid,
            requested_by_user_id=owner.id,
            status=ConnectionStatus.pending,
        )
        session.add_all([mine, theirs, code, request])
        await session.commit()
        ids = (mine.id, theirs.id, code.id, request.id)

    reply = await _rescued(client, mail, raw)
    assert reply.status_code == 200, reply.text
    ended = reply.json()["shares_ended"]
    assert ended["invitations"] == 1
    assert ended["connection_codes"] == 1
    assert ended["connection_requests"] == 1
    assert ended["incomplete"] is False
    async with db.SessionLocal() as session:
        assert (await session.get(Invitation, ids[0])).status == InvitationStatus.pending
        assert (await session.get(Invitation, ids[1])).status == InvitationStatus.revoked
        assert (await session.get(ConnectionCode, ids[2])).revoked_at is not None
        assert (await session.get(UnitConnection, ids[3])).status == ConnectionStatus.revoked
        audited = set(
            await session.scalars(select(AuditLog.action).where(AuditLog.actor_id == str(owner.id)))
        )
    assert {AuditAction.invitation_cancel, AuditAction.connection_revoke} <= audited


async def test_a_reset_cancel_link_reports_no_shares(client, mail):
    """The cancel-only link runs no secure steps, so it reports nothing ended."""
    from tests.account_takeover_support import RESCUE_LINK

    await _register(client, EMAIL, DEVICE)
    await add_passkey(EMAIL, age_hours=48)
    assert (await reset(client, await reset_token_for(client, mail, EMAIL))).status_code == 202
    await mail.flush()
    token = next(
        RESCUE_LINK.search(m["text"]).group(1)
        for m in reversed(mail.to(EMAIL))
        if RESCUE_LINK.search(m["text"])
    )
    assert (await _redeem(client, token)).json() == {"outcome": "reset_cancelled"}


async def test_a_rescue_ends_old_shares_edited_since_the_alert_and_counts_what_it_leaves(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """The attacker re-points an OLD report schedule and switches
    an OLD emergency grant back on. Both end. An invitation already accepted and connections
    already made are left for the owner, and counted so the owner knows to look."""
    from uuid import UUID

    from app.audit.log import record_audit
    from app.models.audit import ActorType
    from app.models.breakglass import BreakGlassGrant
    from app.models.connection import ConnectionStatus, UnitConnection
    from app.models.family import Invitation, InvitationStatus
    from app.models.report import ReportSchedule, ReportTemplate
    from app.services.units import ACCESS_PAUSED_STATUS

    registered = await _register(client, EMAIL, DEVICE)
    headers = _auth(registered["access_token"])
    fid = UUID((await client.get("/me", headers=headers)).json()["units"][0]["id"])
    members = (await client.get(f"/families/{fid}/members", headers=headers)).json()
    member_id = UUID(next(m for m in members if m["is_self"])["id"])
    families = []
    for email, device in (("neighbour@example.com", OTHER_DEVICE), ("cousin@example.com", "d3")):
        other = await _register(client, email, device)
        families.append(
            UUID(
                (await client.get("/me", headers=_auth(other["access_token"]))).json()["units"][0][
                    "id"
                ]
            )
        )
    other_fid, cousin_fid = families
    raw = await _link(EMAIL, age_hours=1)
    owner = await account(EMAIL)
    now = datetime.now(UTC)
    old = now - timedelta(hours=2)
    async with db.SessionLocal() as session:
        old_connection = UnitConnection(
            requester_family_id=fid,
            addressee_family_id=other_fid,
            requested_by_user_id=owner.id,
            status=ConnectionStatus.accepted,
            created_at=old,
            updated_at=old,
        )
        accepted_now = UnitConnection(
            requester_family_id=other_fid,
            addressee_family_id=fid,
            responded_by_user_id=owner.id,
            status=ConnectionStatus.accepted,
            created_at=old,
            updated_at=now,
        )
        requested_now = UnitConnection(
            requester_family_id=fid,
            addressee_family_id=cousin_fid,
            requested_by_user_id=owner.id,
            status=ConnectionStatus.accepted,
        )
        template = ReportTemplate(family_id=fid, member_id=member_id, name="Summary")
        session.add_all([old_connection, accepted_now, requested_now, template])
        await session.flush()

        def schedule() -> ReportSchedule:
            return ReportSchedule(
                family_id=fid,
                template_id=template.id,
                recipient_email="gp@example.com",
                cadence="weekly",
                next_run_at=now + timedelta(days=1),
                created_by_user_id=owner.id,
                created_at=old,
            )

        edited_schedule, kept_schedule = schedule(), schedule()
        for row in (edited_schedule, kept_schedule):
            row.password_hash = "attacker-set"
            row.auth_verifier = b"v" * 32
            row.wrapped_schedule_key = b"k" * 60
        edited_grant = BreakGlassGrant(
            family_id=fid,
            member_id=member_id,
            connection_id=old_connection.id,
            created_by_user_id=None,
            created_at=old,
            updated_at=now,
            wrapped_emergency_key=b"e" * 60,
            sealed_approval=b"a" * 60,
        )
        kept_grant = BreakGlassGrant(
            family_id=fid,
            member_id=member_id,
            connection_id=accepted_now.id,
            created_by_user_id=None,
            created_at=old,
            updated_at=old,
        )
        joined = Invitation(
            family_id=fid,
            invited_by_user_id=owner.id,
            email="attacker@example.com",
            token="d" * 64,
            status=InvitationStatus.accepted,
            expires_at=now + timedelta(days=7),
        )
        joined_before = Invitation(
            family_id=fid,
            invited_by_user_id=owner.id,
            email="sister@example.com",
            token="e" * 64,
            status=InvitationStatus.accepted,
            expires_at=now + timedelta(days=7),
            created_at=old,
        )
        session.add_all(
            [edited_schedule, kept_schedule, edited_grant, kept_grant, joined, joined_before]
        )
        await session.flush()
        for action, resource in (
            (AuditAction.report_schedule_update, edited_schedule.id),
            (AuditAction.break_glass_grant, member_id),
        ):
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id=str(owner.id),
                action=action,
                family_id=fid,
                resource=str(resource),
            )
        await session.commit()
        ids = (edited_schedule.id, kept_schedule.id, edited_grant.id, kept_grant.id)

    reply = await _rescued(client, mail, raw)
    assert reply.status_code == 200, reply.text
    ended = reply.json()["shares_ended"]
    assert ended["schedules_paused"] == 1
    assert ended["emergency_grants"] == 1
    assert ended["members_joined"] == 1
    assert ended["connections_made"] == 2
    assert ended["incomplete"] is False
    async with db.SessionLocal() as session:
        paused = await session.get(ReportSchedule, ids[0])
        assert (paused.active, paused.last_status) == (False, ACCESS_PAUSED_STATUS)
        # Resuming it needs a new password: the one set during the takeover is gone.
        assert (paused.password_hash, paused.auth_verifier, paused.wrapped_schedule_key) == (
            None,
            None,
            None,
        )
        kept = await session.get(ReportSchedule, ids[1])
        assert kept.active is True and kept.wrapped_schedule_key == b"k" * 60
        ended_grant = await session.get(BreakGlassGrant, ids[2])
        assert ended_grant.active is False
        assert (ended_grant.wrapped_emergency_key, ended_grant.sealed_approval) == (None, None)
        assert (await session.get(BreakGlassGrant, ids[3])).active is True


async def test_an_email_change_proved_with_a_recovery_code_still_verifies(
    client, mail, monkeypatch, verification_on
):
    """Spending a recovery code changes the credential epoch, so
    the link must carry the epoch after the spend, or it could never verify. An owner-mail
    re-auth needs the enrolled factor, so the code is spent there."""
    import json

    from app.api.auth import _enc_totp
    from app.config import get_settings
    from app.security import totp
    from tests.test_auth_owner_lane import exchanged, issued

    monkeypatch.setattr(get_settings(), "email_verification", False)
    registered = await _register(client, EMAIL, DEVICE)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    codes = totp.generate_recovery_codes(2)
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == EMAIL))
        user.totp_enabled = True
        user.totp_secret = await _enc_totp(totp.generate_secret(), user.id)
        user.totp_recovery = json.dumps([totp.hash_recovery_code(code) for code in codes])
        await session.commit()
    headers = _auth(registered["access_token"])
    proof = await exchanged(
        client, (await issued(client, mail, email=EMAIL))[0], stage="reauth", headers=headers
    )
    started = await client.post(
        "/auth/change-email",
        headers=headers,
        json={
            "new_email": ATTACKER,
            "current_password": PASSWORD,
            "totp_code": codes[0],
            **proof,
        },
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    assert len(json.loads((await account(EMAIL)).totp_recovery)) == 1  # the code was spent
    reply = await _verify_link(client, mail.last_link_token(ATTACKER), None)
    assert reply.status_code < 300, reply.text
    assert await _no_account(EMAIL)
    assert (await account(ATTACKER)).email == ATTACKER


async def test_a_recovery_service_outage_never_stops_a_rescue_halfway(
    client,
    mail,
    monkeypatch,
    enforced_mode,  # noqa: F811
):
    """The link is spent when the rescue commits. Should the recovery service be down, the
    rescue still ends what was shared since the alert, and the recovery-service hold behind
    the waiting reset is queued to end rather than forgotten."""
    from uuid import UUID, uuid4

    from app.models.connection_code import ConnectionCode
    from app.services.recovery_hsm_client import get_recovery_hsm_client

    registered = await _register(client, EMAIL, DEVICE)
    fid = UUID(
        (await client.get("/me", headers=_auth(registered["access_token"]))).json()["units"][0][
            "id"
        ]
    )
    raw = await _link(EMAIL, age_hours=1)
    owner = await account(EMAIL)
    now = datetime.now(UTC)
    hsm_hold = uuid4()
    async with db.SessionLocal() as session:
        code = ConnectionCode(
            family_id=fid,
            token_hash="d" * 64,
            created_by_user_id=owner.id,
            created_at=now,
            expires_at=now + timedelta(days=30),
        )
        session.add_all(
            [
                code,
                PasswordResetHold(
                    user_id=owner.id,
                    password_hash="x",
                    password_fingerprint="0" * 64,
                    email_fingerprint="0" * 64,
                    release_at=now + timedelta(hours=72),
                    hsm_hold_id=hsm_hold,
                ),
            ]
        )
        await session.commit()
        code_id = code.id

    async def down(*_args, **_kwargs):
        raise ConnectionError("recovery service down")

    monkeypatch.setattr(get_recovery_hsm_client(), "cancel_user_holds", down)
    reply = await _rescued(client, mail, raw)
    assert reply.status_code == 200, reply.text
    assert reply.json()["shares_ended"]["connection_codes"] == 1
    async with db.SessionLocal() as session:
        assert (await session.get(ConnectionCode, code_id)).revoked_at is not None
        assert await session.scalar(select(func.count()).select_from(PasswordResetHold)) == 0
        user = await session.get(User, owner.id, populate_existing=True)
        assert [e["hold_id"] for e in user.pending_hsm_cancels or []] == [str(hsm_hold)]
    assert (await _redeem(client, raw)).status_code != 200  # spent once, as before


async def test_an_address_reserved_between_signup_start_and_finish_is_refused(client, mail):
    """Verification off: an OPAQUE sign-up started while the address was free cannot finish
    once a rescue link has reserved it for its owner."""
    from tests.test_tno_account_support import register_finish_body, register_start

    started, blind = await register_start(client, email=EMAIL, password="Squatter-Pass-1!")
    assert started.status_code == 200, started.text
    await _taken_over(client, mail)  # EMAIL is now free again, but reserved
    body, _ = register_finish_body(started.json(), blind, email=EMAIL, password="Squatter-Pass-1!")
    finished = await client.post("/auth/opaque/register/finish", json=body)
    assert finished.status_code == 409, finished.text


async def test_restoring_the_address_marks_the_72_hour_recovery_copy_out_of_date(
    client,
    mail,
    enforced_mode,  # noqa: F811
):
    """The copy names the address it was sealed under: a rescue that puts the old address
    back leaves it naming the attacker's, so it must be sealed again like after any change."""
    from app.models.family_key import FamilyKey

    registered, token = await _taken_over(client, mail)
    user = await account(ATTACKER)
    async with db.SessionLocal() as session:
        family_id = await session.scalar(
            select(Membership.family_id).where(Membership.user_id == user.id)
        )
        await session.execute(
            update(FamilyKey)
            .where(FamilyKey.family_id == family_id)
            .values(recovery_hsm_wrapped=b"\x00" * 1286, recovery_escrow_stale=False)
        )
        await session.commit()
    reply = await _redeem(client, token)
    assert reply.status_code == 200, reply.text
    async with db.SessionLocal() as session:
        stale = await session.scalar(
            select(FamilyKey.recovery_escrow_stale).where(FamilyKey.family_id == family_id)
        )
    assert stale is True
