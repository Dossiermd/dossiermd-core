"""The family a test's login acts for on the routes that take one (``?family_id=``)."""

from __future__ import annotations


async def home_family(client, token: str) -> str:
    """The family the login registered with."""
    me = await client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200, me.text
    return me.json()["units"][0]["id"]
