"""DM_SIGNUP_MODE: an operator can close self-service sign-up and keep invitations working."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

import app.db as db
from app.models.family import Family
from app.models.user import User
from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup

pytestmark = pytest.mark.asyncio

PASSWORD = "correct horse battery staple"
CLOSED = {
    "code": "signup_closed",
    "message": (
        "This server creates accounts by invitation only. Ask someone who uses it to invite you."
    ),
}


def _body(email: str) -> dict:
    return {
        "email": email,
        "password": PASSWORD,
        "display_name": "Ada",
        "family_name": "Ada's",
        "country": "GB",
        "acceptance": valid_acceptance(),
    }


def _close(monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "signup_mode", "invite")


async def _accounts() -> tuple[int, int]:
    async with db.SessionLocal() as session:
        users = await session.scalar(select(func.count()).select_from(User))
        families = await session.scalar(select(func.count()).select_from(Family))
        return users, families


async def test_sign_up_is_open_by_default(client):
    from app.config import Settings

    assert Settings.model_fields["signup_mode"].default == "open"
    policy = (await client.get("/auth/account-policy")).json()
    assert policy["signup_closed_message"] is None
    assert (await client.post("/auth/register", json=_body("ada@example.com"))).status_code == 201


async def test_a_closed_server_says_so_before_and_refuses_a_new_account(client, monkeypatch):
    _close(monkeypatch)
    policy = (await client.get("/auth/account-policy")).json()
    assert policy["signup_closed_message"] == CLOSED["message"]
    before = await _accounts()
    response = await client.post("/auth/register", json=_body("ada@example.com"))
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == CLOSED
    assert await _accounts() == before


@pytest.mark.usefixtures("verification_on")
async def test_a_code_sent_while_open_cannot_finish_after_closing(client, monkeypatch, mail):
    email = "late@example.com"
    started = await client.post("/auth/register", json=_body(email))
    assert started.status_code == 202, started.text
    await mail.flush()
    _close(monkeypatch)
    before = await _accounts()
    response = await client.post(
        "/auth/register/verify",
        json={"email": email, "code": mail.last_code(email), "password": PASSWORD},
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == CLOSED
    assert await _accounts() == before
    # Nor is a fresh code mailed for it.
    resent = await client.post("/auth/register/resend", json={"email": email})
    assert resent.status_code == 400, resent.text
    assert resent.json()["detail"] == CLOSED


@pytest.mark.usefixtures("verification_on")
async def test_a_closed_server_mails_no_fresh_sign_up_code(client, monkeypatch, mail):
    email = "resend@example.com"
    started = await client.post("/auth/register", json=_body(email))
    assert started.status_code == 202, started.text
    await mail.flush()
    sent = len(mail.to(email))
    _close(monkeypatch)
    response = await client.post("/auth/register/resend", json={"email": email})
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == CLOSED
    await mail.flush()
    assert len(mail.to(email)) == sent


async def test_an_invitation_still_creates_an_account_when_closed(client, monkeypatch, mail):
    owner = await client.post("/auth/register", json=_body("owner@example.com"))
    assert owner.status_code == 201, owner.text
    headers = {"Authorization": f"Bearer {owner.json()['access_token']}"}
    family_id = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    invite = await client.post(
        f"/units/{family_id}/invitations",
        headers=headers,
        json={"email": "guest@example.com", "role": "member"},
    )
    assert invite.status_code == 201, invite.text
    _close(monkeypatch)
    body = {
        "token": invite.json()["token"],
        "password": PASSWORD,
        "display_name": "Guest",
        "country": "GB",
        "acceptance": valid_acceptance(),
    }
    response = await complete_invite_signup(
        client, mail, path="/auth/register-and-accept", body=body
    )
    assert response.status_code == 201, response.text


async def test_the_opaque_sign_up_is_refused_at_its_start_and_its_finish(
    client, monkeypatch
) -> None:
    # The gate runs before any key-service, ceremony or database work, so placeholder key
    # material reaches it: a closed server refuses both ends however far a ceremony got.
    _close(monkeypatch)
    before = await _accounts()
    start = await client.post(
        "/auth/opaque/register/start",
        json={
            "email": "opaque@example.com",
            "blinded_element": "AA",
            "display_name": "Ada",
            "family_name": "Ada's",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert start.status_code == 400, start.text
    assert start.json()["detail"] == CLOSED
    key = "AA"
    finish = await client.post(
        "/auth/opaque/register/finish",
        json={
            "ceremony_id": "c" * 16,
            "opaque_record": key,
            "pub_user_kem": key,
            "pub_user_sign": key,
            "wrapped_user_keys": key,
            "pub_vault": key,
            "pub_vault_private": key,
            "wrapped_vk": key,
            "recovery_wrapped": key,
            "kc_std": key,
            "kc_priv": key,
            "email_code": "123456",
        },
    )
    assert finish.status_code == 400, finish.text
    assert finish.json()["detail"] == CLOSED
    assert await _accounts() == before
