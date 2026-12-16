"""End-to-end auth & unit-creation flow against the live ASGI app."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance
from tests.capability_client import invite_preview
from tests.invitation_helpers import complete_invite_accept, complete_invite_signup

UNAVAILABLE = {"detail": {"code": "capability_unavailable"}}


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str, family_name: str = "My Unit") -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": family_name,
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_register_creates_personal_unit_with_recovery_code(client):
    body = await _register(client, "alice@example.com", "Alice's Records")
    assert body["access_token"] and body["refresh_token"]
    # Recovery phrase is surfaced exactly once at registration (a BIP39 mnemonic).
    assert body["recovery_code"]
    assert len(body["recovery_code"].split()) == 24

    me = (await client.get("/me", headers=_auth(body["access_token"]))).json()
    assert me["email"] == "alice@example.com"
    assert (me["date_style"], me["time_style"]) == ("auto", "auto")
    assert len(me["units"]) == 1
    assert me["units"][0]["is_personal"] is True
    assert me["units"][0]["role"] == "owner"


@pytest.mark.asyncio
async def test_self_member_is_created_in_personal_unit(client):
    body = await _register(client, "bob@example.com")
    token = body["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]

    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    assert len(members) == 1
    assert members[0]["display_name"] == "bob"


@pytest.mark.asyncio
async def test_create_additional_unit(client):
    """One account = one family. An existing member cannot mint another family (typed
    409, nothing created); a membershipless active login creates its first one."""
    from sqlalchemy import delete, select

    from app import db
    from app.models.family import Membership
    from app.models.user import User

    token = (await _register(client, "carol@example.com"))["access_token"]
    refused = await client.post(
        "/units",
        json={"name": "Grandparents", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "family_already_exists"
    assert {u["name"] for u in (await client.get("/units", headers=_auth(token))).json()} == {
        "My Unit"
    }
    async with db.SessionLocal() as session:
        user_id = await session.scalar(select(User.id).where(User.email == "carol@example.com"))
        await session.execute(delete(Membership).where(Membership.user_id == user_id))
        await session.commit()
    created = await client.post(
        "/units",
        json={"name": "Grandparents", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    assert created.json()["recovery_code"]  # each unit has its own recovery code
    assert created.json()["is_personal"] is False

    units = (await client.get("/units", headers=_auth(token))).json()
    assert {u["name"] for u in units} == {"Grandparents"}


@pytest.mark.asyncio
async def test_invite_and_accept_co_membership(client, *, mail):
    owner = await _register(client, "dave@example.com", "The Daves")
    owner_token = owner["access_token"]
    unit_id = (await client.get("/me", headers=_auth(owner_token))).json()["units"][0]["id"]

    # One-account-one-family: a brand-new person joins the inviting family via
    # register-and-accept (no separate personal unit). An existing account trying to join a
    # second family is a 409 (see test_wrong_account_cannot_accept_invitation et al.).
    inv = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "erin@example.com", "role": "member"},
        headers=_auth(owner_token),
    )
    assert inv.status_code == 201, inv.text

    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": inv.json()["token"],
            "password": "correct horse battery staple",
            "display_name": "erin",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    invitee_token = resp.json()["access_token"]

    # Erin belongs to Dave's family — and ONLY that one (no separate personal unit).
    erin_units = (await client.get("/me", headers=_auth(invitee_token))).json()["units"]
    assert {u["id"] for u in erin_units} == {unit_id}
    assert any(u["role"] == "member" for u in erin_units)


@pytest.mark.asyncio
async def test_non_admin_cannot_invite(client):
    owner_token = (await _register(client, "frank@example.com"))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(owner_token))).json()["units"][0]["id"]

    outsider_token = (await _register(client, "mallory@example.com"))["access_token"]
    resp = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "x@example.com"},
        headers=_auth(outsider_token),
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_wrong_account_cannot_accept_invitation(client, *, mail):
    owner_token = (await _register(client, "grace@example.com"))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(owner_token))).json()["units"][0]["id"]
    inv = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "intended@example.com"},
        headers=_auth(owner_token),
    )
    token = inv.json()["token"]

    wrong_token = (await _register(client, "wrong@example.com"))["access_token"]
    resp = await complete_invite_accept(
        client, mail, body={"token": token}, headers=_auth(wrong_token)
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "code_invalid"


async def _age_invitation(invitation_id: str, *, days: int) -> None:
    """Backdate an invite's expiry directly on the DB (no API to age one), so we can
    test the expired-vs-pending distinction the Users page renders."""
    import datetime
    import uuid

    import app.db as _db
    from app.models.family import Invitation

    async with _db.SessionLocal() as session:
        inv = await session.get(Invitation, uuid.UUID(invitation_id))
        assert inv is not None
        inv.expires_at = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=days)
        await session.commit()


@pytest.mark.asyncio
async def test_resend_refreshes_expired_invitation(client):
    owner_token = (await _register(client, "heidi@example.com", "Heidi's House"))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(owner_token))).json()["units"][0]["id"]
    inv = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "ivan@example.com"},
        headers=_auth(owner_token),
    )
    assert inv.status_code == 201, inv.text
    body = inv.json()
    token = body["token"]
    assert body["created_at"]  # issue-time is exposed so the UI can show "sent N ago"

    # Age it past expiry: opening the link now answers the uniform refusal (an expired link).
    await _age_invitation(body["id"], days=1)
    lookup = await invite_preview(client, token)
    assert lookup.status_code == 404
    assert lookup.json() == UNAVAILABLE

    # Resend mints a FRESH token (tokens are hashed at rest, so the raw can't be re-derived),
    # emailed + returned once, with a fresh 7-day window.
    resent = await client.post(
        f"/units/{unit_id}/invitations/{body['id']}/resend",
        headers=_auth(owner_token),
    )
    assert resent.status_code == 200, resent.text
    new_token = resent.json()["token"]
    assert new_token and new_token != token  # a fresh token, not the old one
    assert resent.json()["status"] == "pending"

    # The OLD link is now dead; the NEW link is valid.
    assert (await invite_preview(client, token)).json() == UNAVAILABLE
    lookup2 = await invite_preview(client, new_token)
    assert lookup2.json()["valid"] is True
    assert lookup2.json()["email"] == "ivan@example.com"


@pytest.mark.asyncio
async def test_non_admin_cannot_resend(client):
    owner_token = (await _register(client, "judy@example.com"))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(owner_token))).json()["units"][0]["id"]
    inv = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "k@example.com"},
        headers=_auth(owner_token),
    )
    inv_id = inv.json()["id"]

    outsider_token = (await _register(client, "oscar@example.com"))["access_token"]
    resp = await client.post(
        f"/units/{unit_id}/invitations/{inv_id}/resend",
        headers=_auth(outsider_token),
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_cannot_resend_accepted_invitation(client, *, mail):
    owner_token = (await _register(client, "peggy@example.com", "Peggy's Place"))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(owner_token))).json()["units"][0]["id"]
    inv = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "quentin@example.com"},
        headers=_auth(owner_token),
    )
    inv_id = inv.json()["id"]
    accept = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": inv.json()["token"],
            "password": "correct horse battery staple",
            "display_name": "quentin",
            "country": "GB",
        },
    )
    assert accept.status_code == 201, accept.text

    resp = await client.post(
        f"/units/{unit_id}/invitations/{inv_id}/resend",
        headers=_auth(owner_token),
    )
    assert resp.status_code == 409


def _free_port() -> int:
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.mark.asyncio
async def test_change_email_e2e_over_dummy_smtp(client, monkeypatch):
    """End-to-end change-email: password re-auth → address switched → old token invalidated
    (token_version bump) → sign in with the NEW address → and BOTH addresses actually receive a
    notification over SMTP, captured by a real local dummy SMTP server (aiosmtpd)."""
    pytest.importorskip("aiosmtpd")
    from aiosmtpd.controller import Controller

    from app.services.email import SMTPEmailSender

    received: list[list[str]] = []

    class _Handler:
        async def handle_DATA(self, server, session, envelope):  # noqa: N802 - aiosmtpd hook
            received.append(list(envelope.rcpt_tos))
            return "250 Message accepted"

    port = _free_port()
    controller = Controller(_Handler(), hostname="127.0.0.1", port=port)
    controller.start()
    try:
        sender = SMTPEmailSender(
            host="127.0.0.1",
            port=port,
            username="",
            password="",
            use_tls=False,
            from_addr="noreply@dossiermd.test",
        )
        monkeypatch.setattr("app.services.email.get_email_sender", lambda: sender)

        pw = "correct horse battery staple"
        token = (await _register(client, "old-addr@example.com"))["access_token"]

        resp = await client.post(
            "/auth/change-email",
            headers=_auth(token),
            json={"new_email": "new-addr@example.com", "current_password": pw},
        )
        assert resp.status_code == 204, resp.text

        # Old access token is invalid now (token_version bumped) — every session logged out.
        assert (await client.get("/me", headers=_auth(token))).status_code == 401

        # Sign in with the NEW address; the OLD address no longer authenticates.
        good = await client.post(
            "/auth/login", json={"email": "new-addr@example.com", "password": pw}
        )
        assert good.status_code == 200, good.text
        assert good.json().get("access_token")
        me = (await client.get("/me", headers=_auth(good.json()["access_token"]))).json()
        assert me["email_status"] == "unchecked"
        gone = await client.post(
            "/auth/login", json={"email": "old-addr@example.com", "password": pw}
        )
        assert gone.status_code == 401

        # Both addresses were emailed over real SMTP (old = security notice, new = confirmation).
        # The notices are spawned after the commit, so wait for them rather than relying on
        # the logins above happening to take long enough.
        from app.services.email import drain_spawned_emails

        await drain_spawned_emails(timeout=10)
        flat = {addr for rcpts in received for addr in rcpts}
        assert "old-addr@example.com" in flat
        assert "new-addr@example.com" in flat
    finally:
        controller.stop()


@pytest.mark.asyncio
async def test_change_email_rejects_wrong_password_and_taken_address(client):
    pw = "correct horse battery staple"
    token = (await _register(client, "acct1@example.com"))["access_token"]
    await _register(client, "acct2@example.com")  # already-taken address

    bad = await client.post(
        "/auth/change-email",
        headers=_auth(token),
        json={"new_email": "fresh@example.com", "current_password": "not-my-password"},
    )
    assert bad.status_code == 400

    taken = await client.post(
        "/auth/change-email",
        headers=_auth(token),
        json={"new_email": "acct2@example.com", "current_password": pw},
    )
    assert taken.status_code == 409

    # A wrong-password / taken attempt must NOT have changed the address.
    me = (await client.get("/me", headers=_auth(token))).json()
    assert me["email"] == "acct1@example.com"


async def test_password_screening_preserves_raw_argon2_and_legacy_login(client, monkeypatch):
    import unicodedata
    from unittest.mock import AsyncMock

    from sqlalchemy import select

    import app.db as db
    from app.api import auth as auth_api
    from app.models.user import User
    from app.security.passwords import hash_password_async

    candidate = "  E\u0301toiles drift beyond seven quilts  "
    real_hash = auth_api.hash_password_async
    wrapped = AsyncMock(wraps=real_hash)
    monkeypatch.setattr(auth_api, "hash_password_async", wrapped)
    response = await client.post(
        "/auth/register",
        json={
            "email": "raw-password@fiction.example",
            "password": candidate,
            "display_name": "Leonie",
            "family_name": "Records",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert response.status_code == 201, response.text
    wrapped.assert_awaited_once_with(candidate)
    for password, expected in [
        (candidate, 200),
        (candidate.strip(), 401),
        (unicodedata.normalize("NFC", candidate), 401),
    ]:
        login = await client.post(
            "/auth/login", json={"email": "raw-password@fiction.example", "password": password}
        )
        assert login.status_code == expected, login.text
    for password in ("DossierMD2026!!!", "legacy" * 60):
        async with db.SessionLocal() as session:
            user = await session.scalar(
                select(User).where(User.email == "raw-password@fiction.example")
            )
            user.password_hash = await hash_password_async(password)
            await session.commit()
        login = await client.post(
            "/auth/login", json={"email": "raw-password@fiction.example", "password": password}
        )
        assert login.status_code == 200, login.text
