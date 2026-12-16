"""A proof used only on the device can be settled.

Unlocking the keys in place and sharing a family key both need the password-derived key, which
the client can only obtain from a proof start. The start charges one failed attempt (its answer
lets one password guess be tested offline). Without a way to settle it, five such unlocks in a
row locked the owner out of their own account.
"""

from __future__ import annotations

import pytest

from app.services.ratelimit import auth_account_key
from tests.test_tno_account_support import bearer, reauth_proof, register

pytestmark = pytest.mark.asyncio

PASSWORD = "Correct-Horse-Battery-77!"


def _failures(policy, email: str) -> int:
    return policy.failures.get(auth_account_key(email), {}).get("count", 0)


async def test_a_valid_device_only_proof_clears_the_attempt_its_start_charged(
    client, memory_auth_policy
):
    email = "settle@example.com"
    account = await register(client, email=email, password=PASSWORD)
    headers = bearer(account["tokens"])

    for _ in range(4):  # unsettled, these would leave four of the five allowed failures
        proof = await reauth_proof(client, account)
        assert _failures(memory_auth_policy, email) == 1  # the start is charged...
        settled = await client.post(
            "/auth/opaque/reauth/finish",
            headers=headers,
            json={"ceremony_id": proof["opaque_ceremony_id"], "ke3": proof["opaque_ke3"]},
        )
        assert settled.status_code == 204, settled.text
        assert _failures(memory_auth_policy, email) == 0  # ...and a valid proof clears it

    # The ceremony is spent: the same pair cannot be replayed on a sensitive form.
    replay = await client.post(
        "/auth/opaque/reauth/finish",
        headers=headers,
        json={"ceremony_id": proof["opaque_ceremony_id"], "ke3": proof["opaque_ke3"]},
    )
    assert replay.status_code == 400, replay.text


async def test_a_wrong_password_proof_is_refused_and_stays_charged(client, memory_auth_policy):
    email = "settle-wrong@example.com"
    account = await register(client, email=email, password=PASSWORD)
    proof = await reauth_proof(client, account, password="Not-The-Password-00!")
    refused = await client.post(
        "/auth/opaque/reauth/finish",
        headers=bearer(account["tokens"]),
        json={"ceremony_id": proof["opaque_ceremony_id"], "ke3": proof["opaque_ke3"]},
    )
    assert refused.status_code == 400, refused.text
    assert _failures(memory_auth_policy, email) == 1  # the guess still counts


async def test_listing_or_sharing_member_keys_does_not_wipe_recorded_failures(
    client, memory_auth_policy
):
    """A signed-in session could erase the account's failed-attempt count by calling the
    member-key endpoints, giving unlimited password guesses through the proof start."""
    email = "settle-ledger@example.com"
    account = await register(client, email=email, password=PASSWORD)
    headers = bearer(account["tokens"])
    await reauth_proof(client, account, password="Not-The-Password-00!")  # charged, unsettled
    assert _failures(memory_auth_policy, email) == 1
    listed = await client.get(f"/units/{account['family_id']}/member-keys/public", headers=headers)
    assert listed.status_code == 200, listed.text
    assert _failures(memory_auth_policy, email) == 1


async def test_a_strict_mode_proof_start_is_charged(client, memory_auth_policy):
    """The strict-mode endpoint hands out KE2 too; it must cost an attempt like every other
    proof start."""
    from app.security.opaque import b64u_encode, opaque_client_start_login

    email = "settle-strict@example.com"
    account = await register(client, email=email, password=PASSWORD)
    state = opaque_client_start_login("Some-Guess-00!", user_identity=email)
    started = await client.post(
        "/auth/strict-tno",
        headers=bearer(account["tokens"]),
        json={"family_id": str(account["family_id"]), "rebind_ke1": b64u_encode(state.ke1)},
    )
    assert started.status_code == 200, started.text
    assert started.json()["rebind_ke2"]
    assert _failures(memory_auth_policy, email) == 1
