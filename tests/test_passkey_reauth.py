"""On a passkey-only account the factor-gated step-ups need the passkey.

A TOTP account must send a code with its password; an account whose second factor is a passkey
must send a user-verifying assertion, begun at ``/auth/step-up/passkey/begin`` with purpose
``reauth``. Real WebAuthn assertions, signed by ``recent_auth_cases.assertion``.
"""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock

import jwt
import pytest
from sqlalchemy import select

from app import db
from app.api.auth import PASSKEY_REQUIRED
from app.config import get_settings
from app.models.api_key import PersonalAccessToken
from app.models.passkey import WebauthnCredential
from app.security.tokens import decode_token
from tests.recent_auth_cases import (  # noqa: F401
    actor_for,
    add_passkey,
    assertion,
    clock,
    receipt_store,
)
from tests.session_cases import issue_access

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("memory_auth_policy")]


@pytest.fixture
async def actor(client, receipt_store, clock):  # noqa: F811
    return await actor_for(client)


async def _begin(client, actor, purpose: str = "reauth") -> dict:
    begun = await client.post(
        "/auth/step-up/passkey/begin",
        headers=actor.headers,
        json={"purpose": purpose, "family_id": actor.family_id},
    )
    assert begun.status_code == 200, begun.text
    return begun.json()


async def _proof(client, actor, credential, purpose: str = "reauth") -> dict:
    begun = await _begin(client, actor, purpose)
    return {
        "passkey_handle": begun["handle"],
        "passkey_assertion": assertion(credential, begun["options"]),
    }


async def _passkey_ids(actor) -> set:
    async with db.SessionLocal() as session:
        return set(
            await session.scalars(
                select(WebauthnCredential.id).where(WebauthnCredential.user_id == actor.user_id)
            )
        )


async def _delete(client, actor, credential_id, **proof):
    return await client.request(
        "DELETE",
        f"/auth/passkeys/{credential_id}",
        headers=actor.headers,
        json={"current_password": actor.password, **proof},
    )


async def test_removing_a_passkey_needs_the_passkey(client, actor):
    credential = await add_passkey(actor)
    refused = await _delete(client, actor, credential.id)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == PASSKEY_REQUIRED
    assert await _passkey_ids(actor) == {credential.id}

    removed = await _delete(client, actor, credential.id, **await _proof(client, actor, credential))
    assert removed.status_code == 204, removed.text
    assert await _passkey_ids(actor) == set()


def _renewed(actor):
    """The next access token of the same session, as the app gets one when its token runs out."""
    settings = get_settings()
    secret = settings.jwt_secret.get_secret_value()
    claims = decode_token(actor.token, expected_type="access")
    token = jwt.encode({**claims, "exp": claims["exp"] - 1}, secret, algorithm="HS256")
    assert token != actor.token
    return replace(actor, token=token, headers={"Authorization": f"Bearer {token}"})


async def test_a_token_renewed_during_the_prompt_keeps_the_passkey_valid(client, actor):
    credential = await add_passkey(actor)
    proof = await _proof(client, actor, credential)
    removed = await _delete(client, _renewed(actor), credential.id, **proof)
    assert removed.status_code == 204, removed.text


async def test_another_session_cannot_use_the_passkey_prompt(client, actor):
    credential = await add_passkey(actor)
    proof = await _proof(client, actor, credential)
    token = await issue_access(actor.user_id)
    other = replace(actor, token=token, headers={"Authorization": f"Bearer {token}"})
    refused = await _delete(client, other, credential.id, **proof)
    assert refused.status_code == 400, refused.text
    assert await _passkey_ids(actor) == {credential.id}


async def test_adding_a_passkey_needs_the_passkey(client, actor, monkeypatch):
    from app.api import passkeys as passkey_routes

    # The receipt store holds step-up ceremonies only; the registration state is not under test.
    monkeypatch.setattr(
        passkey_routes.passkeys, "begin_registration", AsyncMock(return_value={"rp": {}})
    )
    credential = await add_passkey(actor)
    body = {"current_password": actor.password}
    refused = await client.post("/auth/passkeys/register/begin", headers=actor.headers, json=body)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == PASSKEY_REQUIRED

    proof = await _proof(client, actor, credential)
    begun = await client.post(
        "/auth/passkeys/register/begin", headers=actor.headers, json={**body, **proof}
    )
    assert begun.status_code == 200, begun.text
    async with db.SessionLocal() as session:
        stored = await session.get(WebauthnCredential, credential.id)
    assert stored.sign_count == 1 and stored.last_used_at is not None


async def test_minting_an_api_token_needs_the_passkey(client, actor):
    credential = await add_passkey(actor)
    body = {"name": "automation", "scopes": ["read"], "current_password": actor.password}
    refused = await client.post("/me/api-tokens", headers=actor.headers, json=body)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == PASSKEY_REQUIRED
    async with db.SessionLocal() as session:
        assert await session.scalar(select(PersonalAccessToken.id)) is None

    proof = await _proof(client, actor, credential)
    minted = await client.post("/me/api-tokens", headers=actor.headers, json={**body, **proof})
    assert minted.status_code == 201, minted.text


async def test_the_password_step_up_is_refused_on_a_passkey_only_account(client, actor):
    credential = await add_passkey(actor)
    by_password = await client.post(
        "/auth/step-up",
        headers=actor.headers,
        json={
            "purpose": "sharing",
            "family_id": actor.family_id,
            "current_password": actor.password,
        },
    )
    assert by_password.status_code == 400, by_password.text
    assert by_password.json()["detail"] == PASSKEY_REQUIRED
    begun = await _begin(client, actor, "sharing")
    by_passkey = await client.post(
        "/auth/step-up",
        headers=actor.headers,
        json={
            "purpose": "sharing",
            "family_id": actor.family_id,
            "passkey_handle": begun["handle"],
            "credential": assertion(credential, begun["options"]),
        },
    )
    assert by_passkey.status_code == 200, by_passkey.text


async def test_a_password_alone_still_works_without_a_passkey(client, actor):
    minted = await client.post(
        "/me/api-tokens",
        headers=actor.headers,
        json={"name": "automation", "scopes": ["read"], "current_password": actor.password},
    )
    assert minted.status_code == 201, minted.text


async def test_a_reauth_ceremony_never_mints_a_receipt(client, actor):
    credential = await add_passkey(actor)
    begun = await _begin(client, actor)
    response = await client.post(
        "/auth/step-up",
        headers=actor.headers,
        json={
            "purpose": "reauth",
            "family_id": actor.family_id,
            "passkey_handle": begun["handle"],
            "credential": assertion(credential, begun["options"]),
        },
    )
    assert response.status_code == 422, response.text


async def test_a_sharing_ceremony_cannot_stand_in_for_a_reauth(client, actor):
    credential = await add_passkey(actor)
    proof = await _proof(client, actor, credential, purpose="sharing")
    refused = await _delete(client, actor, credential.id, **proof)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "reauth_failed"
    assert await _passkey_ids(actor) == {credential.id}


async def test_a_reauth_assertion_is_spent_once(client, actor):
    credential = await add_passkey(actor)
    second = await add_passkey(actor)
    proof = await _proof(client, actor, credential)
    assert (await _delete(client, actor, second.id, **proof)).status_code == 204
    replay = await _delete(client, actor, credential.id, **proof)
    assert replay.status_code == 400, replay.text
    assert await _passkey_ids(actor) == {credential.id}


# On a passkey-only account a recovery phrase is itself a
# takeover (``/auth/recover-account`` resets the password and deletes every passkey), so every
# route that reveals one needs the passkey too, not the password alone.


async def _membershipless(actor) -> None:
    """POST /units creates only a FIRST family; reach its re-auth as a login with none."""
    from sqlalchemy import delete

    from app import db
    from app.models.family import Membership

    async with db.SessionLocal() as session:
        await session.execute(delete(Membership).where(Membership.user_id == actor.user_id))
        await session.commit()


async def test_a_new_unit_needs_the_passkey(client, actor):
    credential = await add_passkey(actor)
    # The ceremony runs while the login still has its family; then it has none.
    proof = await _proof(client, actor, credential)
    await _membershipless(actor)
    body = {"name": "Second family", "password": actor.password}
    refused = await client.post("/units", headers=actor.headers, json=body)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == PASSKEY_REQUIRED

    created = await client.post("/units", headers=actor.headers, json={**body, **proof})
    assert created.status_code in (200, 201), created.text
    assert created.json()["recovery_code"]


async def test_reissuing_the_recovery_phrase_needs_the_passkey(client, actor):
    credential = await add_passkey(actor)
    path = f"/units/{actor.family_id}/recovery-phrase"
    refused = await client.post(path, headers=actor.headers, json={"password": actor.password})
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == PASSKEY_REQUIRED

    proof = await _proof(client, actor, credential)
    reissued = await client.post(
        path, headers=actor.headers, json={"password": actor.password, **proof}
    )
    assert reissued.status_code == 200, reissued.text


async def test_an_empty_passkey_handle_is_never_a_proof(client, actor):
    """An empty handle once passed the "exactly one proof" check yet counted as no passkey,
    so ``DELETE /auth/reset-hold`` ran a re-auth that required nothing."""
    await add_passkey(actor)
    empty = {"passkey_handle": "", "passkey_assertion": {"id": "x"}}
    cancel = await client.request("DELETE", "/auth/reset-hold", headers=actor.headers, json=empty)
    assert cancel.status_code == 422, cancel.text
    await _membershipless(actor)
    unit = await client.post(
        "/units",
        headers=actor.headers,
        json={"name": "Second family", "password": actor.password, **empty},
    )
    assert unit.status_code == 422, unit.text


# The biggest erasures took the password alone on a passkey-only account.


async def test_erasing_a_family_needs_the_passkey(client, actor):
    credential = await add_passkey(actor)
    path = f"/families/{actor.family_id}/erase"
    body = {"password": actor.password, "confirm": "DELETE"}
    refused = await client.post(path, headers=actor.headers, json=body)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == PASSKEY_REQUIRED

    proof = await _proof(client, actor, credential)
    erased = await client.post(path, headers=actor.headers, json={**body, **proof})
    assert erased.status_code == 202, erased.text
    async with db.SessionLocal() as session:
        assert (await session.get(WebauthnCredential, credential.id)).sign_count == 1


async def test_closing_the_account_needs_the_passkey(client, actor):
    credential = await add_passkey(actor)
    body = {"confirm": True, "password": actor.password}
    refused = await client.post("/auth/close-account", headers=actor.headers, json=body)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == PASSKEY_REQUIRED

    proof = await _proof(client, actor, credential)
    closed = await client.post("/auth/close-account", headers=actor.headers, json={**body, **proof})
    assert closed.status_code < 300, closed.text


async def test_minting_a_claim_permission_needs_the_passkey(client, mail, monkeypatch, request):
    from types import SimpleNamespace
    from uuid import UUID

    from app.api import units
    from tests.claim_helpers import PASSWORD, claim_case, person_url
    from tests.erasure_helpers import _auth

    # The sharing step-up and the mint limit in front of it are covered elsewhere; the passkey
    # ceremony's store goes in once the invitation (which needs the real one) is accepted.
    monkeypatch.setattr(units, "require_sharing_auth", AsyncMock())
    monkeypatch.setattr(units, "claim_mutation_limit", AsyncMock())
    case = await claim_case(client, mail)
    request.getfixturevalue("receipt_store")
    me = (await client.get("/me", headers=_auth(case["owner"]))).json()
    owner = SimpleNamespace(
        headers=_auth(case["owner"]), family_id=case["fid"], user_id=UUID(me["id"])
    )
    credential = await add_passkey(owner)
    url = person_url(case) + "/claim-grants"
    body = {"claimant_user_id": case["uid"], "current_password": PASSWORD}
    refused = await client.post(url, headers=owner.headers, json=body)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == PASSKEY_REQUIRED

    proof = await _proof(client, owner, credential)
    minted = await client.post(url, headers=owner.headers, json={**body, **proof})
    assert minted.status_code == 201, minted.text
    async with db.SessionLocal() as session:
        assert (await session.get(WebauthnCredential, credential.id)).sign_count == 1


async def test_changing_the_email_needs_the_passkey(client, actor):
    """The sign-in address is a way back in: a password alone must not move it on an
    account whose second factor is a passkey."""
    credential = await add_passkey(actor)
    body = {"new_email": "moved-away@example.com", "current_password": actor.password}
    refused = await client.post("/auth/change-email", headers=actor.headers, json=body)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == PASSKEY_REQUIRED

    proof = await _proof(client, actor, credential)
    moved = await client.post("/auth/change-email", headers=actor.headers, json={**body, **proof})
    assert moved.status_code in (202, 204), moved.text


async def test_reissuing_a_recovery_phrase_needs_the_authenticator_code(client, actor):
    """A fresh phrase resets the password: an account with an authenticator app sends its code."""
    import time

    from app.models.user import User
    from app.security import totp

    secret = totp.generate_secret()
    async with db.SessionLocal() as session:
        row = await session.get(User, actor.user_id)
        row.totp_enabled, row.totp_secret = True, secret
        await session.commit()
    path = f"/units/{actor.family_id}/recovery-phrase"
    refused = await client.post(path, headers=actor.headers, json={"password": actor.password})
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == "two-factor code is required"

    code = totp._hotp(secret, int(time.time()) // 30)
    body = {"password": actor.password, "totp_code": code}
    reissued = await client.post(path, headers=actor.headers, json=body)
    assert reissued.status_code == 200, reissued.text
    assert reissued.json()["recovery_phrase"]
