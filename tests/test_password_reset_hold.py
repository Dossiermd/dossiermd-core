"""A reset on an account with a passkey and no TOTP waits 72 hours.

Real routes on SQLite in both session modes; the release cron runs against the same database.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update

from app import db
from app.models.audit import AuditAction, AuditLog
from app.models.passkey import WebauthnCredential
from app.models.password_reset_hold import PasswordResetHold
from app.models.schedule import Notification
from app.models.user import User
from app.services import email_budgets
from app.services import password_reset_hold as holds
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
    session_mode,  # noqa: F401
)

EMAIL = "hold@example.com"
DEVICE = "hold-device-0001"


async def _hold(email: str = EMAIL) -> PasswordResetHold | None:
    user = await account(email)
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(PasswordResetHold).where(PasswordResetHold.user_id == user.id)
        )


async def _audits(action: AuditAction) -> int:
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(func.count()).select_from(AuditLog).where(AuditLog.action == action)
        )


async def _make_due(email: str = EMAIL) -> None:
    user = await account(email)
    async with db.SessionLocal() as session:
        await session.execute(
            update(PasswordResetHold)
            .where(PasswordResetHold.user_id == user.id)
            .values(release_at=datetime.now(UTC) - timedelta(minutes=1))
        )
        await session.commit()


async def _release() -> int:
    async with db.SessionLocal() as session:
        return await holds.release_due_holds(session)


async def _cancelled_mails(mail, email: str) -> list[dict]:
    await mail.flush()
    return [m for m in mail.to(email) if "was cancelled" in m["subject"]]


async def _passkey_only(client, *, age_hours: float = 48) -> dict:
    registered = await _register(client, EMAIL, DEVICE)
    await add_passkey(EMAIL, age_hours=age_hours)
    return registered


async def _placed(client, mail) -> None:
    token = await reset_token_for(client, mail, EMAIL)
    reply = await reset(client, token)
    assert reply.status_code == 202, reply.text


async def test_a_reset_with_totp_is_immediate_and_strips_passkeys(
    client,
    mail,
    session_mode,  # noqa: F811
):
    """An attacker-added passkey goes at once, because password + TOTP still gates."""
    await _passkey_only(client)
    await enable_totp(EMAIL, age_hours=48)
    token = await reset_token_for(client, mail, EMAIL)
    reply = await reset(client, token)
    assert reply.status_code == 204, reply.text
    assert await _hold() is None
    assert await passkey_ids(EMAIL) == set()
    assert await _audits(AuditAction.password_reset_held) == 0


async def test_a_reset_with_neither_factor_is_immediate(
    client,
    mail,
    session_mode,  # noqa: F811
):
    await _register(client, EMAIL, DEVICE)
    token = await reset_token_for(client, mail, EMAIL)
    assert (await reset(client, token)).status_code == 204
    assert await _hold() is None


async def test_a_passkey_only_reset_is_held_and_changes_nothing(
    client,
    mail,
    session_mode,  # noqa: F811
):
    registered = await _passkey_only(client)
    before = await account(EMAIL)
    token = await reset_token_for(client, mail, EMAIL)
    started = datetime.now(UTC)
    reply = await reset(client, token)
    assert reply.status_code == 202, reply.text
    body = reply.json()
    assert body["held"] is True
    release_at = datetime.fromisoformat(body["release_at"])
    assert timedelta(hours=71, minutes=59) < release_at - started < timedelta(hours=72, seconds=30)
    after = await account(EMAIL)
    assert (after.password_hash, after.token_version, after.email_verified_at) == (
        before.password_hash,
        before.token_version,
        before.email_verified_at,
    )
    assert len(await passkey_ids(EMAIL)) == 1
    token_header = _auth(registered["access_token"])
    assert (await client.get("/me", headers=token_header)).status_code == 200
    assert await _audits(AuditAction.password_reset_held) == 1
    assert (await password_login(client, EMAIL, device=DEVICE)).status_code == 200


async def test_the_owner_gets_a_cancel_link_and_a_bell_row(
    client,
    mail,
    session_mode,  # noqa: F811
):
    headers = _auth((await _passkey_only(client))["access_token"])
    await _placed(client, mail)
    await mail.flush()
    held = [m for m in mail.to(EMAIL) if "waiting" in m["subject"]]
    assert len(held) == 1 and "/secure-account#token=" in held[0]["text"]
    user = await account(EMAIL)
    async with db.SessionLocal() as session:
        kinds = list(
            await session.scalars(select(Notification.kind).where(Notification.user_id == user.id))
        )
    assert kinds.count("security_reset_hold") == 1
    fid = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    bell = (await client.get(f"/families/{fid}/notifications", headers=headers)).json()
    held_rows = [n for n in bell if n["kind"] == "security_reset_hold"]
    assert [n["reset_hold_kind"] for n in held_rows] == ["reset"]


async def test_the_link_is_spent_by_a_hold(
    client,
    mail,
    session_mode,  # noqa: F811
):
    await _passkey_only(client)
    token = await reset_token_for(client, mail, EMAIL)
    assert (await reset(client, token)).status_code == 202
    again = await reset(client, token, "a second new passphrase 456")
    # Prepare: the body route's 400; enforce: the spent link's uniform open refusal.
    assert again.status_code in (400, 404), again.text
    assert (await _hold()).password_hash


async def test_a_replacement_swaps_the_hash_and_restarts_the_clock(
    client,
    mail,
    memory_auth_policy,
    session_mode,  # noqa: F811
):
    await _passkey_only(client)
    await _placed(client, mail)
    first = await _hold()
    earlier = first.release_at - timedelta(hours=5)
    async with db.SessionLocal() as session:
        await session.execute(update(PasswordResetHold).values(release_at=earlier))
        await session.commit()
    # A fresh link: the one-a-minute and mail budget rules are not the point here.
    memory_auth_policy.links.clear()
    email_budgets._console_store.values.clear()
    token = await reset_token_for(client, mail, EMAIL)
    reply = await reset(client, token, "a second new passphrase 456")
    assert reply.status_code == 202, reply.text
    second = await _hold()
    assert second.password_hash != first.password_hash
    # The replacement's password gets the full 72 hours of notice, not the 67 left on the first.
    assert second.release_at > first.release_at
    assert second.id == first.id
    returned = datetime.fromisoformat(reply.json()["release_at"])
    assert returned.replace(tzinfo=None) == second.release_at.replace(tzinfo=None)


async def test_release_applies_everything_a_reset_applies(
    client,
    mail,
    session_mode,  # noqa: F811
):
    registered = await _passkey_only(client)
    token_header = _auth(registered["access_token"])
    await _placed(client, mail)
    assert await _release() == 0  # not due yet
    await _make_due()
    assert await _release() == 1
    assert await _hold() is None
    assert await passkey_ids(EMAIL) == set()
    assert await _audits(AuditAction.password_reset_hold_released) == 1
    assert (await client.get("/me", headers=token_header)).status_code == 401
    assert (await password_login(client, EMAIL, device=DEVICE)).status_code == 401
    fresh = await password_login(client, EMAIL, NEW_PASSWORD, device=DEVICE)
    assert fresh.status_code == 200 and fresh.json()["access_token"]
    await mail.flush()
    assert any("has now taken effect" in m["text"] for m in mail.to(EMAIL))


async def test_a_changed_password_cancels_at_release(
    client,
    mail,
    session_mode,  # noqa: F811
):
    await _passkey_only(client)
    await _placed(client, mail)
    user = await account(EMAIL)
    async with db.SessionLocal() as session:
        await session.execute(
            update(User).where(User.id == user.id).values(password_hash="$argon2id$other")
        )
        await session.commit()
    await _make_due()
    assert await _release() == 0
    assert await _hold() is None
    assert (await account(EMAIL)).password_hash == "$argon2id$other"
    assert await _audits(AuditAction.password_reset_hold_cancelled) == 1
    cancelled = await _cancelled_mails(mail, EMAIL)  # never silent
    assert len(cancelled) == 1 and "sign-in settings changed" in cancelled[0]["text"]


async def test_a_changed_email_cancels_at_release(
    client,
    mail,
    session_mode,  # noqa: F811
):
    await _passkey_only(client)
    await _placed(client, mail)
    before = await account(EMAIL)
    async with db.SessionLocal() as session:
        await session.execute(
            update(User).where(User.id == before.id).values(email="moved@example.com")
        )
        await session.commit()
    await _make_due("moved@example.com")
    assert await _release() == 0
    assert (await account("moved@example.com")).password_hash == before.password_hash
    assert await _audits(AuditAction.password_reset_hold_cancelled) == 1


async def test_enabling_totp_keeps_the_hold_but_cancels_at_release(
    client,
    mail,
    session_mode,  # noqa: F811
):
    await _passkey_only(client)
    await _placed(client, mail)
    before = await account(EMAIL)
    await enable_totp(EMAIL, age_hours=0)
    assert await _hold() is not None
    await _make_due()
    assert await _release() == 0
    assert await _hold() is None
    assert (await account(EMAIL)).password_hash == before.password_hash


async def test_an_inactive_account_cancels_at_release(
    client,
    mail,
):
    await _passkey_only(client)
    await _placed(client, mail)
    user = await account(EMAIL)
    async with db.SessionLocal() as session:
        await session.execute(update(User).where(User.id == user.id).values(is_active=False))
        await session.commit()
    await _make_due()
    assert await _release() == 0
    assert await _audits(AuditAction.password_reset_hold_released) == 0
    assert await _cancelled_mails(mail, EMAIL) == []  # a closed login is not written to


async def test_one_bad_row_does_not_block_the_rest(client, mail, monkeypatch):
    await _passkey_only(client)
    await _placed(client, mail)
    await _make_due()

    async def broken(*args, **kwargs):
        raise RuntimeError("store failure")

    monkeypatch.setattr(holds, "apply_reset_locked", broken)
    assert await _release() == 0
    assert await _hold() is not None  # retried next minute


async def test_change_password_deletes_the_hold(
    client,
    mail,
    session_mode,  # noqa: F811
):
    registered = await _passkey_only(client)
    await _placed(client, mail)
    reply = await client.post(
        "/auth/change-password",
        headers=_auth(registered["access_token"]),
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert reply.status_code == 200, reply.text
    assert await _hold() is None
    assert await _audits(AuditAction.password_reset_hold_cancelled) == 1


async def test_an_email_change_deletes_the_hold(
    client,
    mail,
    monkeypatch,
    session_mode,  # noqa: F811
):
    registered = await _passkey_only(client)
    await _placed(client, mail)
    # Change email asks for the enrolled passkey too.
    (passkey,) = await passkey_ids(EMAIL)
    _passkey_proves(monkeypatch, passkey)
    reply = await client.post(
        "/auth/change-email",
        headers=_auth(registered["access_token"]),
        json={"new_email": "moved@example.com", "current_password": PASSWORD, **_PASSKEY_PROOF},
    )
    assert reply.status_code == 204, reply.text
    assert await _hold("moved@example.com") is None


async def test_a_verified_email_change_deletes_the_hold(client, mail, monkeypatch):
    from app.config import get_settings

    registered = await _passkey_only(client)
    await _placed(client, mail)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    (passkey,) = await passkey_ids(EMAIL)
    _passkey_proves(monkeypatch, passkey)
    headers = _auth(registered["access_token"])
    started = await client.post(
        "/auth/change-email",
        headers=headers,
        json={"new_email": "moved@example.com", "current_password": PASSWORD, **_PASSKEY_PROOF},
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    code = mail.last_code("moved@example.com")
    assert (
        await client.post("/auth/email/confirm", headers=headers, json={"code": code})
    ).status_code == 204
    assert await _hold("moved@example.com") is None


async def test_recovery_phrase_stays_immediate_and_clears_the_hold(
    client,
    mail,
    session_mode,  # noqa: F811
):
    """The phrase is not an inbox proof, so it never waits."""
    registered = await _passkey_only(client)
    await _placed(client, mail)
    reply = await client.post(
        "/auth/recover-account",
        json={
            "email": EMAIL,
            "recovery_code": registered["recovery_code"],
            "new_password": NEW_PASSWORD,
        },
    )
    assert reply.status_code == 204, reply.text
    assert await _hold() is None
    assert await passkey_ids(EMAIL) == set()


async def test_me_shows_the_release_time_and_the_owner_can_cancel(
    client,
    mail,
    session_mode,  # noqa: F811
):
    registered = await _passkey_only(client)
    headers = _auth(registered["access_token"])
    assert (await client.get("/me", headers=headers)).json()["reset_hold_release_at"] is None
    await _placed(client, mail)
    shown = (await client.get("/me", headers=headers)).json()["reset_hold_release_at"]
    assert shown is not None
    before = await account(EMAIL)
    proof = {"current_password": PASSWORD}
    reply = await client.request("DELETE", "/auth/reset-hold", headers=headers, json=proof)
    assert reply.status_code == 204, reply.text
    assert await _hold() is None
    assert await _audits(AuditAction.password_reset_hold_cancelled) == 1
    after = await account(EMAIL)
    assert (after.password_hash, after.token_version) == (
        before.password_hash,
        before.token_version,
    )
    assert (await client.get("/me", headers=headers)).json()["reset_hold_release_at"] is None
    # Idempotent, and no second audit row.
    again = await client.request("DELETE", "/auth/reset-hold", headers=headers, json=proof)
    assert again.status_code == 204, again.text
    assert await _audits(AuditAction.password_reset_hold_cancelled) == 1


async def test_cancelling_needs_a_session(client):
    assert (await client.delete("/auth/reset-hold")).status_code == 401


async def test_the_mailed_link_cancels_the_hold_and_nothing_else(
    client,
    mail,
    session_mode,  # noqa: F811
):
    registered = await _passkey_only(client)
    await _placed(client, mail)
    token = await rescue_token_for(mail, EMAIL)
    before = await account(EMAIL)
    reply = await client.post("/auth/rescue", json={"token": token})
    assert reply.status_code == 200, reply.text
    assert reply.json() == {"outcome": "reset_cancelled"}
    assert await _hold() is None
    after = await account(EMAIL)
    assert (after.password_hash, after.token_version) == (
        before.password_hash,
        before.token_version,
    )
    assert (await client.get("/me", headers=_auth(registered["access_token"]))).status_code == 200
    assert len(await passkey_ids(EMAIL)) == 1
    assert await _audits(AuditAction.account_rescued) == 0
    assert await _audits(AuditAction.password_reset_hold_cancelled) == 1


async def test_a_cancel_link_is_dead_once_the_reset_has_applied(
    client,
    mail,
    session_mode,  # noqa: F811
):
    """It must never say "your password hasn't changed" after it did."""
    await _passkey_only(client)
    await _placed(client, mail)
    token = await rescue_token_for(mail, EMAIL)
    await _make_due()
    assert await _release() == 1
    reply = await client.post("/auth/rescue", json={"token": token})
    assert reply.status_code == 400
    assert reply.json()["detail"]["code"] == "rescue_invalid"


def test_the_hold_length_is_the_contract():
    assert holds.RESET_HOLD_HOURS == 72


async def _cancel(client, headers, body=None):
    extra = {} if body is None else {"json": body}
    return await client.request("DELETE", "/auth/reset-hold", headers=headers, **extra)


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


async def test_a_session_alone_cannot_cancel_a_held_reset(
    client,
    mail,
    session_mode,  # noqa: F811
):
    """Whoever holds a session (an attacker's passkey sign-in) must
    not be able to stop the owner's reset with nothing more."""
    registered = await _passkey_only(client)
    headers = _auth(registered["access_token"])
    await _placed(client, mail)
    refused = await _cancel(client, headers)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "reauth_required"
    wrong = await _cancel(client, headers, {"current_password": "not the password at all"})
    assert wrong.status_code == 400, wrong.text
    assert await _hold() is not None


async def test_a_passkey_added_after_the_reset_cannot_cancel_it(
    client,
    mail,
    monkeypatch,
    session_mode,  # noqa: F811
):
    registered = await _passkey_only(client)
    headers = _auth(registered["access_token"])
    await _placed(client, mail)
    newer = await add_passkey(EMAIL, age_hours=0)
    _passkey_proves(monkeypatch, newer)
    refused = await _cancel(client, headers, _PASSKEY_PROOF)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "passkey_too_new"
    assert await _hold() is not None


async def test_a_passkey_from_before_the_reset_cancels_it(
    client,
    mail,
    monkeypatch,
    session_mode,  # noqa: F811
):
    registered = await _register(client, EMAIL, DEVICE)
    older = await add_passkey(EMAIL, age_hours=48)
    await _placed(client, mail)
    _passkey_proves(monkeypatch, older)
    reply = await _cancel(client, _auth(registered["access_token"]), _PASSKEY_PROOF)
    assert reply.status_code == 204, reply.text
    assert await _hold() is None


async def test_owner_cancel_commits_when_the_recovery_service_is_down(
    client,
    mail,
    session_mode,  # noqa: F811
):
    """A recovery-service outage must not roll the owner's cancel back: the hold and the
    staged grant go, the end of the recovery-service hold is queued for the minute cron."""
    import uuid

    import httpx

    from app.services.recovery_hsm_client import (
        RecoveryHsmClient,
        get_recovery_hsm_client,
        set_recovery_hsm_client_for_tests,
    )

    class _Unreachable(RecoveryHsmClient):
        def _active(self) -> bool:
            return True

        async def cancel_hold(self, hold_id, *, reason: str) -> None:
            raise httpx.ConnectError("recovery service unreachable")

        async def cancel_user_holds(self, user_id, *, reason: str) -> None:
            raise httpx.ConnectError("recovery service unreachable")

    registered = await _passkey_only(client)
    headers = _auth(registered["access_token"])
    await _placed(client, mail)
    hsm_hold = uuid.uuid4()
    grant_hold = uuid.uuid4()
    user = await account(EMAIL)
    async with db.SessionLocal() as session:
        await session.execute(
            update(PasswordResetHold)
            .where(PasswordResetHold.user_id == user.id)
            .values(hsm_hold_id=hsm_hold)
        )
        await session.execute(
            update(User)
            .where(User.id == user.id)
            .values(staged_credential={"kind": "grant", "hsm_hold_id": str(grant_hold)})
        )
        await session.commit()

    prev = get_recovery_hsm_client()
    set_recovery_hsm_client_for_tests(_Unreachable())
    try:
        reply = await _cancel(client, headers, {"current_password": PASSWORD})
    finally:
        set_recovery_hsm_client_for_tests(prev)
    assert reply.status_code == 204, reply.text
    assert await _hold() is None
    after = await account(EMAIL)
    assert after.staged_credential is None
    queued = {entry["hold_id"] for entry in after.pending_hsm_cancels or []}
    assert queued == {str(hsm_hold), str(grant_hold)}


async def test_the_release_cron_never_applies_a_recovery_escrow_hold(
    client,
    mail,
    session_mode,  # noqa: F811
):
    """An escrow hold is finished by the device that started it (its release deletes the
    row). On a login without an OPAQUE record the cron would otherwise "reset" to the hash
    the hold copied, sign every device out and strip the passkeys."""
    import uuid

    await _passkey_only(client)
    await _placed(client, mail)
    user = await account(EMAIL)
    async with db.SessionLocal() as session:
        await session.execute(
            update(PasswordResetHold)
            .where(PasswordResetHold.user_id == user.id)
            .values(hsm_hold_id=uuid.uuid4())
        )
        await session.commit()
    await _make_due()
    before = await account(EMAIL)
    assert await _release() == 0
    assert await _hold() is not None
    after = await account(EMAIL)
    assert (after.password_hash, after.token_version) == (
        before.password_hash,
        before.token_version,
    )
    assert len(await passkey_ids(EMAIL)) == 1
    assert await _audits(AuditAction.password_reset_hold_released) == 0
