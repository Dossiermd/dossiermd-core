"""Country at sign-up: the core's side of the market gate.

Every account-creation path collects a declared country. Whether a market is served is not
the core's business: it asks ``Extension.signup_country_refusal`` (``app/extensions.py``) and,
with no extension, sign-up is open everywhere. The hosted policy and its operator routes are
tested by the hosted suite. Here a stand-in hook pins the two
rules the core owns:

* the refusal is **451**, never 403 — the mobile clients treat 401/403 as "the
  server ended this session" and wipe the offline vault (``OfflinePolicy.kt``);
* the check runs **before** the duplicate-email lookup, so a refused country can never be
  used as an account-existence oracle.
"""

from __future__ import annotations

import pytest

from app.api import auth as auth_api
from app.api import opaque_auth
from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup

PASSWORD = "correct horse battery staple"
REFUSAL = "Not in your country yet."


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str, country: str = "GB", **extra):
    return await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PASSWORD,
            "display_name": email.split("@")[0],
            "family_name": "Records",
            "country": country,
            **extra,
        },
    )


@pytest.fixture
def refuse_ru(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stand-in extension hook that refuses only RU."""

    async def refusal(session, country):
        return REFUSAL if country == "RU" else None

    monkeypatch.setattr(opaque_auth, "signup_country_refusal", refusal)
    monkeypatch.setattr(auth_api, "signup_country_refusal", refusal)  # the public check


# --- country collection at registration ------------------------------------------


@pytest.mark.asyncio
async def test_register_requires_a_country(client):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "nocountry@example.com",
            "password": PASSWORD,
            "display_name": "N",
            "family_name": "N",
        },
    )
    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_register_rejects_an_unknown_country_code(client):
    resp = await _register(client, "badcountry@example.com", country="XX")
    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_register_stores_the_country_normalised_to_upper_case(client):
    resp = await _register(client, "lower@example.com", country="de")
    assert resp.status_code == 201, resp.text
    me = (await client.get("/me", headers=_auth(resp.json()["access_token"]))).json()
    assert me["country"] == "DE"


# --- the refusal, through the extension hook ---------------------------------------


@pytest.mark.asyncio
async def test_a_refused_country_gets_451_and_a_structured_detail(client, refuse_ru):
    resp = await _register(client, "blocked@example.com", country="RU")
    # 451, NOT 403: a 403 here would trip OfflinePolicy.isSessionRejected on mobile.
    assert resp.status_code == 451, resp.text
    assert resp.json()["detail"] == {
        "code": "country_unavailable",
        "country": "RU",
        "message": REFUSAL,
    }
    assert (await _register(client, "fine@example.com", country="GB")).status_code == 201


@pytest.mark.asyncio
async def test_the_country_is_checked_before_the_duplicate_email_lookup(client, refuse_ru):
    """Registering a KNOWN email from a refused country answers 451, not 409."""
    assert (await _register(client, "taken@example.com", country="GB")).status_code == 201
    resp = await _register(client, "taken@example.com", country="RU")
    assert resp.status_code == 451, resp.text


@pytest.mark.asyncio
async def test_a_refused_country_creates_no_account(client, refuse_ru, monkeypatch):
    await _register(client, "ghost@example.com", country="RU")

    async def open_everywhere(session, country):
        return None

    monkeypatch.setattr(opaque_auth, "signup_country_refusal", open_everywhere)
    assert (await _register(client, "ghost@example.com", country="RU")).status_code == 201


# --- the sibling creation paths collect country -------------------------------------


@pytest.mark.asyncio
async def test_invite_acceptance_requires_a_valid_country(client, *, mail):
    owner = await _register(client, "owner2@example.com", country="GB")
    owner_token = owner.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(owner_token))).json()["units"][0]["id"]
    inv = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "invitee2@example.com", "role": "member"},
        headers=_auth(owner_token),
    )

    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": inv.json()["token"],
            "password": PASSWORD,
            "display_name": "x",
        },
    )
    assert resp.status_code == 422, resp.text


# --- the public pre-submit check --------------------------------------------------


@pytest.mark.asyncio
async def test_public_check_reports_an_available_country(client):
    resp = await client.get("/auth/country-availability", params={"country": "GB"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["country"] == "GB"
    assert body["available"] is True
    assert body["message"] is None


@pytest.mark.asyncio
async def test_public_check_reports_a_refused_country_with_the_hook_copy(client, refuse_ru):
    resp = await client.get("/auth/country-availability", params={"country": "ru"})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"country": "RU", "available": False, "message": REFUSAL}


@pytest.mark.asyncio
async def test_public_check_rejects_an_unknown_country_code(client):
    resp = await client.get("/auth/country-availability", params={"country": "XX"})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_graduation_requires_a_valid_country(client, *, mail):
    owner = await _register(client, "gradowner2@example.com", country="GB")
    owner_token = owner.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(owner_token))).json()["units"][0]["id"]
    kid = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Grown Kid", "relationship_label": "Son"},
        headers=_auth(owner_token),
    )
    invite = await client.post(
        f"/families/{unit_id}/members/{kid.json()['id']}/graduation-invite",
        json={"email": "grad2@example.com"},
        headers=_auth(owner_token),
    )

    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": PASSWORD,
        },
    )
    assert resp.status_code == 422, resp.text
