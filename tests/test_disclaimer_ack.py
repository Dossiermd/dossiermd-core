"""One-time medical-advice acknowledgment on the user account (PATCH /me)."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


@pytest.mark.asyncio
async def test_disclaimer_ack_unset_then_set_and_sticky(client):
    token = await _register(client, "ack@example.com")

    async def ack_value() -> str | None:
        # Read through /me so the value always comes back in the same (DB-read) form —
        # comparing the in-memory PATCH response to a DB round-trip is format-brittle.
        return (await client.get("/me", headers=_auth(token))).json()["disclaimer_acknowledged_at"]

    # A fresh account has not acknowledged the notice.
    assert await ack_value() is None

    # Acknowledge it → now set.
    await client.patch("/me", json={"acknowledge_disclaimer": True}, headers=_auth(token))
    first = await ack_value()
    assert first is not None

    # Re-acknowledging does not move the timestamp (one-time, set-once).
    await client.patch("/me", json={"acknowledge_disclaimer": True}, headers=_auth(token))
    assert await ack_value() == first

    # A normal profile edit (without the flag) leaves the acknowledgment intact.
    await client.patch("/me", json={"display_name": "Acked"}, headers=_auth(token))
    assert await ack_value() == first
