"""Shared helpers for the critical-path integration suite (``tests/integration/``).

Every test in this suite drives the REAL ASGI app over the in-memory SQLite harness
(``tests/conftest.py`` — the ``client`` fixture), so these are true end-to-end
integration tests: HTTP in, HTTP out, real routing / auth / ORM / crypto.

The suite's job is **one critical (happy) path per feature** — register → act →
observe the core effect — as the fast smoke layer that catches cross-cutting
breakage. Deeper edge-case coverage stays in the per-feature ``tests/test_*.py``
files; this suite is the navigable "every feature's main flow works" guarantee.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select

import app.db as db
from app.models.feature_flag import FeatureFlag
from tests.account_acceptance import valid_acceptance

PASSWORD = "correct horse battery staple"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@dataclass
class Ctx:
    """A registered account + its family, ready to act against."""

    token: str
    refresh: str
    family_id: str
    self_member_id: str

    @property
    def h(self) -> dict[str, str]:
        return auth(self.token)


async def register(client, email: str | None = None) -> Ctx:
    """Register a fresh account and resolve its family + self-member.

    Email defaults to a unique address so tests never collide on the unique
    ``users.email`` constraint even when run together.
    """
    email = email or f"it-{uuid.uuid4().hex[:12]}@example.com"
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PASSWORD,
            "display_name": email.split("@")[0],
            "family_name": "Integration unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    token = body["access_token"]
    me = (await client.get("/me", headers=auth(token))).json()
    family_id = me["units"][0]["id"]
    members = (await client.get(f"/families/{family_id}/members", headers=auth(token))).json()
    self_member_id = next(m for m in members if m["is_self"])["id"]
    return Ctx(
        token=token,
        refresh=body["refresh_token"],
        family_id=family_id,
        self_member_id=self_member_id,
    )


async def enable_flag(key: str) -> None:
    """Switch on a feature that ships off by default: a missing flag row uses the registered
    default (``KNOWN_FLAGS``), so a test of a launch-disabled feature must opt in."""
    async with db.SessionLocal() as session:
        row = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == key))
        if row is None:
            row = FeatureFlag(key=key, description=key)
            session.add(row)
        row.default_enabled, row.rules = True, {}
        await session.commit()


async def add_member(client, ctx: Ctx, name: str = "Relative", **extra) -> str:
    """Create a managed (login-less) family member; returns its id."""
    resp = await client.post(
        f"/families/{ctx.family_id}/members",
        json={"display_name": name, **extra},
        headers=ctx.h,
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]
