"""The six features held back from the initial launch.

``year_review``, ``genetics``, ``insurance``, ``screening``, ``travel`` and
``treatments`` ship switched OFF: their ``KNOWN_FLAGS`` default is False and migration
0140 seeds a ``default_enabled=false`` row on every instance, so a fresh deployment
hides them from the nav on all four clients and 404s their endpoints. An operator turns
any of them back on from the admin console (or per-user via ``rules.allow``).

Note the SQLite test lane builds tables with ``Base.metadata.create_all`` and never runs
migrations (``tests/conftest.py:169``), so the seeded rows do NOT exist here — an absent
row uses its registered default without an admin seeding call.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

import app.db as _db
from app.models.feature_flag import FeatureFlag
from app.services.feature_flags import (
    KNOWN_FLAGS,
    ensure_known_flags,
    resolve_target_flags,
)
from tests.account_acceptance import valid_acceptance

# The features held back from launch. Mirrors the baseline migration's seed list.
LAUNCH_DISABLED = ["year_review", "genetics", "insurance", "screening", "travel", "treatments"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str) -> tuple[str, str]:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Launch",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, unit_id


async def _disable(key: str) -> None:
    """Seed the operator flag row the way the baseline migration does on a real instance."""
    async with _db.SessionLocal() as session:
        session.add(FeatureFlag(key=key, description=key, default_enabled=False, rules={}))
        await session.commit()


def test_launch_features_ship_disabled_by_default() -> None:
    """The curated registry is what a fresh instance seeds from, so the default lives here."""
    defaults = {key: default for key, _desc, default in KNOWN_FLAGS}
    for key in LAUNCH_DISABLED:
        assert key in defaults, f"{key} missing from KNOWN_FLAGS"
        assert defaults[key] is False, f"{key} must ship switched off"


def test_other_features_still_ship_enabled() -> None:
    """Guard against a blanket flip — only the six are held back."""
    defaults = {key: default for key, _desc, default in KNOWN_FLAGS}
    for key in ("measurements", "medications", "documents", "labs"):
        assert defaults[key] is True, f"{key} must stay on"


@pytest.mark.asyncio
async def test_seeded_launch_flags_resolve_off(client) -> None:
    """End to end: once the rows exist, the resolved map a client reads says False."""
    token, _unit = await _ctx(client, "seeded@example.com")
    me = (await client.get("/me", headers=_auth(token))).json()
    user_id = uuid.UUID(me["id"])

    async with _db.SessionLocal() as session:
        await ensure_known_flags(session)
        await session.commit()

    async with _db.SessionLocal() as session:
        resolved = await resolve_target_flags(session, user_id=user_id, family_id=uuid.UUID(_unit))

    for key in LAUNCH_DISABLED:
        assert resolved[key] is False, f"{key} should resolve off"
    assert resolved["measurements"] is True


@pytest.mark.asyncio
async def test_ensure_known_flags_never_reenables_a_disabled_flag(client) -> None:
    """An operator who switches one back on must not be overridden on the next admin visit."""
    await _disable("genetics")
    async with _db.SessionLocal() as session:
        await ensure_known_flags(session)
        await session.commit()

    async with _db.SessionLocal() as session:
        flag = (
            await session.execute(select(FeatureFlag).where(FeatureFlag.key == "genetics"))
        ).scalar_one()
    assert flag.default_enabled is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("flag", "path"),
    [
        ("genetics", "genetic-variants"),
        ("insurance", "insurance-policies"),
        ("insurance", "insurance-claims"),
        ("insurance", "medical-expenses"),
        ("treatments", "treatment-cycles"),
    ],
)
async def test_gated_endpoint_404s_when_flag_off(client, flag: str, path: str) -> None:
    """A switched-off feature must be unreachable by hand-crafted request, not merely
    hidden from the nav — and 404, so it looks absent rather than denied."""
    token, unit_id = await _ctx(client, f"off-{flag}-{path}@example.com")
    await _disable(flag)
    resp = await client.get(f"/families/{unit_id}/{path}", headers=_auth(token))
    assert resp.status_code == 404, resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "genetic-variants",
        "insurance-policies",
        "insurance-claims",
        "medical-expenses",
        "treatment-cycles",
    ],
)
async def test_default_off_endpoint_refuses_without_flag_row(client, path: str) -> None:
    """Deleting a row restores its registered default-off launch policy."""
    token, unit_id = await _ctx(client, f"on-{path}@example.com")
    resp = await client.get(f"/families/{unit_id}/{path}", headers=_auth(token))
    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"] == "feature not available"
