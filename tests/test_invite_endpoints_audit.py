"""Invite endpoints tell the truth about email and disclose a graduation's link.

The three endpoints that mint an invite link — create, graduation-invite and resend — say
what happened to the invite email in THIS response (``InvitationOut.email_delivery``):
``"sent"`` only when a real sender accepted it, ``"not_configured"`` when the server only
prints mail (the default console backend: nothing left the server), ``"failed"`` when the
send raised. A failure never fails the invite (the link is still returned and still works),
and neither the invitee's address nor the SMTP error text reaches the response or the log.
Lists carry no delivery claim. The public lookup says whether accepting a graduation invite
will also link the two families (``keep_connected``), so the accept page can disclose it.

Real ASGI app over in-memory SQLite (conftest ``client``); fake senders are installed on
``app.services.email.get_email_sender``.
"""

from __future__ import annotations

import logging
import smtplib

import pytest
from fastapi import HTTPException

from app.schemas import InvitationOut
from app.services import email_budgets
from app.services.email import ConsoleEmailSender, EmailSender
from tests.capability_client import invite_preview
from tests.test_graduation import _add_member, _auth, _ctx, _graduation_invite

SMTP_SECRET = "relay-secret-detail"


class _CaptureSender(EmailSender):
    """A real (non-console) sender whose relay accepts everything."""

    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []

    async def send(self, *, to: str, subject: str, text: str) -> None:
        self.sent.append({"to": to, "subject": subject, "text": text})


class _RaisingSender(EmailSender):
    """A relay that refuses — its error text must never reach a response or a log line."""

    async def send(self, *, to: str, subject: str, text: str) -> None:
        raise smtplib.SMTPAuthenticationError(535, f"5.7.8 {SMTP_SECRET}".encode())


# param id -> (sender factory, expected email_delivery)
_SENDERS = {
    "console": (ConsoleEmailSender, "not_configured"),
    "capture": (_CaptureSender, "sent"),
    "raise": (_RaisingSender, "failed"),
}


def _install(monkeypatch, sender: EmailSender) -> None:
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(
        settings, "email_backend", "console" if isinstance(sender, ConsoleEmailSender) else "smtp"
    )
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.test")
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: sender)


async def _lookup(client, token: str) -> dict:
    resp = await invite_preview(client, token)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _invite(client, owner, unit, email: str):
    return await client.post(
        f"/units/{unit}/invitations",
        json={"email": email, "role": "member"},
        headers=_auth(owner),
    )


# --------------------------------------------------------------------- create


@pytest.mark.asyncio
async def test_invite_reports_not_configured_on_the_default_console_backend(client):
    """The shipped default only PRINTS the email — the response must not imply it was sent."""
    owner, unit = await _ctx(client, "deliv-console-owner@example.com")
    resp = await _invite(client, owner, unit, "console-invitee@example.com")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["email_delivery"] == "not_configured"
    assert body["token"]


@pytest.mark.asyncio
async def test_invite_reports_sent_only_when_a_real_sender_accepts(client, monkeypatch):
    owner, unit = await _ctx(client, "deliv-sent-owner@example.com")
    sender = _CaptureSender()
    _install(monkeypatch, sender)

    resp = await _invite(client, owner, unit, "sent-invitee@example.com")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["email_delivery"] == "sent"
    assert len(sender.sent) == 1
    assert sender.sent[0]["to"] == "sent-invitee@example.com"
    assert f"/accept-invite#token={body['token']}" in sender.sent[0]["text"]


@pytest.mark.asyncio
async def test_invite_reports_failed_and_still_returns_a_working_link_when_smtp_raises(
    client, monkeypatch, caplog
):
    owner, unit = await _ctx(client, "deliv-fail-owner@example.com")
    invitee = "smtp-refused-invitee@example.com"
    _install(monkeypatch, _RaisingSender())
    caplog.clear()
    caplog.set_level(logging.WARNING)

    resp = await _invite(client, owner, unit, invitee)

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["email_delivery"] == "failed"
    # The enum is the only delivery information: no extra key, no SMTP detail anywhere.
    assert set(body) == set(InvitationOut.model_fields)
    assert SMTP_SECRET not in resp.text
    assert "5.7.8" not in resp.text
    assert (await _lookup(client, body["token"]))["valid"] is True

    # Invariant 7: the invitee's address and the relay's text never reach a log line (the
    # traceback included) — the exception CLASS is enough for an operator.
    assert invitee not in caplog.text
    assert SMTP_SECRET not in caplog.text
    assert any("SMTPAuthenticationError" in rec.getMessage() for rec in caplog.records)


# ------------------------------------------------------------ graduation / resend


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", list(_SENDERS))
async def test_graduation_invite_reports_email_delivery(client, monkeypatch, mode):
    factory, expected = _SENDERS[mode]
    sender = factory()
    owner, unit = await _ctx(client, f"deliv-grad-{mode}@example.com")
    kid = await _add_member(client, owner, unit, "Grad Kid")
    _install(monkeypatch, sender)

    resp = await _graduation_invite(client, owner, unit, kid["id"], f"grad-{mode}@example.com")

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["email_delivery"] == expected
    assert SMTP_SECRET not in resp.text
    token, _, key = body["token"].partition("&gk=")  # the test device adds the new family's key
    assert key and (await _lookup(client, token))["valid"] is True
    if isinstance(sender, _CaptureSender):
        mail = sender.sent[0]["text"]
        assert f"/accept-invite#token={token}" in mail and key not in mail


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", list(_SENDERS))
async def test_resend_reports_email_delivery_and_returns_the_fresh_link(client, monkeypatch, mode):
    factory, expected = _SENDERS[mode]
    sender = factory()
    owner, unit = await _ctx(client, f"deliv-resend-{mode}@example.com")
    first = await _invite(client, owner, unit, f"resend-{mode}@example.com")
    assert first.status_code == 201, first.text
    original = first.json()["token"]
    _install(monkeypatch, sender)

    resent = await client.post(
        f"/units/{unit}/invitations/{first.json()['id']}/resend", headers=_auth(owner)
    )

    assert resent.status_code == 200, resent.text
    body = resent.json()
    assert body["email_delivery"] == expected
    assert SMTP_SECRET not in resent.text
    fresh = body["token"]
    assert fresh and fresh != original
    assert (await _lookup(client, fresh))["valid"] is True
    stale = await invite_preview(client, original)
    if expected == "failed":
        # Nothing reached the invitee, so the link they already have still opens.
        assert stale.status_code == 200, stale.text
    else:
        # The superseded link no longer opens: the uniform capability refusal.
        assert stale.status_code == 404
        assert stale.json() == {"detail": {"code": "capability_unavailable"}}
    if isinstance(sender, _CaptureSender):
        assert f"/accept-invite#token={fresh}" in sender.sent[0]["text"]


# ------------------------------------------------------------------------- list


@pytest.mark.asyncio
async def test_listed_invitations_carry_no_delivery_claim(client, monkeypatch):
    """Guard: a list never re-sends, so no row may claim anything about delivery (and the raw
    token is never recoverable) — even right after a send that WAS accepted."""
    owner, unit = await _ctx(client, "deliv-list-owner@example.com")
    _install(monkeypatch, _CaptureSender())
    assert (await _invite(client, owner, unit, "listed@example.com")).status_code == 201
    kid = await _add_member(client, owner, unit, "Listed Kid")
    grad = await _graduation_invite(client, owner, unit, kid["id"], "listed-kid@example.com")
    assert grad.status_code == 201, grad.text

    rows = await client.get(f"/units/{unit}/invitations", headers=_auth(owner))
    assert rows.status_code == 200, rows.text
    assert len(rows.json()) == 2
    for row in rows.json():
        assert row["email_delivery"] is None
        assert row["token"] is None


# ----------------------------------------------------------------- public lookup


@pytest.mark.asyncio
async def test_graduation_lookup_discloses_keep_connected(client):
    """Accepting a graduation invite whose inviter chose "keep connected" also links the two
    families — the public lookup must say so (and only for such an invite)."""
    owner, unit = await _ctx(client, "keep-conn-owner@example.com")
    linked_kid = await _add_member(client, owner, unit, "Linked Kid")
    apart_kid = await _add_member(client, owner, unit, "Apart Kid")

    linked = await _graduation_invite(
        client, owner, unit, linked_kid["id"], "linked-kid@example.com", create_connection=True
    )
    apart = await _graduation_invite(
        client, owner, unit, apart_kid["id"], "apart-kid@example.com", create_connection=False
    )
    join = await _invite(client, owner, unit, "keep-conn-joiner@example.com")
    for resp in (linked, apart, join):
        assert resp.status_code == 201, resp.text

    looked = await _lookup(client, linked.json()["token"])
    assert looked["valid"] is True and looked["keep_connected"] is True
    assert (await _lookup(client, apart.json()["token"]))["keep_connected"] is False
    assert (await _lookup(client, join.json()["token"]))["keep_connected"] is False
    # The public lookup never carries the admin-only delivery claim.
    assert "email_delivery" not in looked


async def _resend(client, owner, unit, invitation_id: str) -> dict:
    resp = await client.post(
        f"/units/{unit}/invitations/{invitation_id}/resend", headers=_auth(owner)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_invitation_resend_over_the_mail_budget_keeps_the_mailed_link(client, monkeypatch):
    """An exhausted recipient budget sends nothing, says so, and leaves the mailed link alone."""
    from app.services.email_budgets import MailIntent, reserve_email

    owner, unit = await _ctx(client, "budget-owner@example.com")
    invitee = "budget-invitee@example.com"
    sender = _CaptureSender()
    _install(monkeypatch, sender)
    first = (await _invite(client, owner, unit, invitee)).json()
    with pytest.raises(HTTPException):  # spend what is left of the recipient's pool
        for i in range(20):
            await reserve_email(MailIntent("invitation", invitee, f"spent-{i}", None, unit))

    body = await _resend(client, owner, unit, first["id"])

    assert body["email_delivery"] == "failed"
    assert len(sender.sent) == 1
    assert (await _lookup(client, first["token"]))["valid"] is True


@pytest.mark.asyncio
async def test_invitation_resend_keeps_at_most_two_links_until_one_is_sent(client, monkeypatch):
    owner, unit = await _ctx(client, "two-links-owner@example.com")
    _install(monkeypatch, _CaptureSender())
    first = (await _invite(client, owner, unit, "two-links@example.com")).json()
    _install(monkeypatch, _RaisingSender())
    second = await _resend(client, owner, unit, first["id"])
    third = await _resend(client, owner, unit, first["id"])
    # The delivered link wins over the one nobody was sent.
    assert (await invite_preview(client, first["token"])).status_code == 200
    assert (await invite_preview(client, second["token"])).status_code == 404
    assert (await invite_preview(client, third["token"])).status_code == 200

    email_budgets._console_store.values.clear()  # the three mails above spent the hour's budget
    _install(monkeypatch, _CaptureSender())
    fourth = await _resend(client, owner, unit, first["id"])
    assert fourth["email_delivery"] == "sent"
    for dead in (first, second, third):
        assert (await invite_preview(client, dead["token"])).status_code == 404
    assert (await invite_preview(client, fourth["token"])).status_code == 200


@pytest.mark.asyncio
async def test_invitation_resend_never_extends_the_old_link(client, monkeypatch):
    import datetime as dt
    import uuid

    import app.db as db
    from app.models.family import Invitation

    owner, unit = await _ctx(client, "old-expiry-owner@example.com")
    _install(monkeypatch, _CaptureSender())
    first = (await _invite(client, owner, unit, "old-expiry@example.com")).json()
    _install(monkeypatch, _RaisingSender())
    second = await _resend(client, owner, unit, first["id"])
    async with db.SessionLocal() as session:
        row = await session.get(Invitation, uuid.UUID(first["id"]))
        kept_until = row.previous_expires_at.replace(tzinfo=dt.UTC)
        assert kept_until == dt.datetime.fromisoformat(first["expires_at"])
        row.previous_expires_at = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1)
        await session.commit()
    assert (await invite_preview(client, first["token"])).status_code == 404
    assert (await invite_preview(client, second["token"])).status_code == 200


@pytest.mark.asyncio
async def test_invitation_resend_slow_mail_settles_only_its_own_link(client, monkeypatch):
    """A mail that lands late never retires the link a newer resend is keeping."""
    import uuid

    from app.services.invitations import retire_previous_link
    from app.services.share_link import hash_token

    owner, unit = await _ctx(client, "late-owner@example.com")
    _install(monkeypatch, _CaptureSender())
    first = (await _invite(client, owner, unit, "late@example.com")).json()
    _install(monkeypatch, _RaisingSender())
    second = await _resend(client, owner, unit, first["id"])
    third = await _resend(client, owner, unit, first["id"])
    await retire_previous_link(uuid.UUID(first["id"]), hash_token(second["token"]))
    assert (await invite_preview(client, first["token"])).status_code == 200
    await retire_previous_link(uuid.UUID(first["id"]), hash_token(third["token"]))
    assert (await invite_preview(client, first["token"])).status_code == 404
