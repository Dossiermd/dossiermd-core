"""A login that leaves or is removed keeps no way into the family's vault.

Before the fix ``detach_login`` deleted only the membership: the departed login's family-key
wraps, API tokens and AI-assistant grants for that family stayed. A re-invite handed the old
wraps back through ``/auth/vault-keys`` and the old tokens worked again, and the reset guard
counted the departed login as a second key holder, so the only remaining holder could reset
by inbox alone and lose the family's data.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

import app.db as appdb
from app.models.api_key import PersonalAccessToken
from app.models.family import Membership, Role
from app.models.family_key import FamilyMemberKey
from app.models.mcp_connector import McpGrant, McpToken
from app.models.user import User
from app.services import password_reset_hold as holds
from app.services.units import detach_login
from tests.test_tno_account_support import register

pytestmark = pytest.mark.asyncio

PASSWORD = "Correct-Horse-Battery-77!"


async def _second_holder(owner: dict, other: dict, *, member: bool = True) -> None:
    """``other`` holds a wrap of ``owner``'s family key, with API access to that family."""
    family_id = owner["family_id"]
    async with appdb.SessionLocal() as db:
        if member:
            db.add(Membership(family_id=family_id, user_id=other["user_id"], role=Role.member))
        db.add(
            FamilyMemberKey(
                family_id=family_id,
                user_id=other["user_id"],
                key_epoch=1,
                wrapped_vk=os.urandom(1276),
                signer_user_id=owner["user_id"],
                signature=os.urandom(64),
            )
        )
        db.add(
            PersonalAccessToken(
                user_id=other["user_id"],
                family_id=family_id,
                name="dashboard",
                token_hash=os.urandom(32).hex(),
                last_four="abcd",
                scopes=["measurements:read"],
                wrapped_dk_standard=os.urandom(60),
            )
        )
        grant = McpGrant(
            user_id=other["user_id"], family_id=family_id, name="assistant", scope="read"
        )
        db.add(grant)
        await db.flush()
        db.add(
            McpToken(
                grant_id=grant.id,
                family_id=family_id,
                kind="access",
                token_hash=os.urandom(32).hex(),
                last_four="wxyz",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
                wrapped_dk_standard=os.urandom(60),
            )
        )
        await db.commit()


async def test_leaving_removes_the_wraps_and_ends_the_tokens(client):
    owner = await register(client, email="stays@example.com", password=PASSWORD)
    other = await register(client, email="leaves@example.com", password=PASSWORD)
    await _second_holder(owner, other)
    family_id, user_id = owner["family_id"], other["user_id"]

    async with appdb.SessionLocal() as db:
        await detach_login(db, family_id, user_id, actor_id=str(user_id), reason="leave")
        await db.commit()

    async with appdb.SessionLocal() as db:
        wraps = await db.scalars(
            select(FamilyMemberKey).where(
                FamilyMemberKey.family_id == family_id, FamilyMemberKey.user_id == user_id
            )
        )
        assert list(wraps) == []
        token = await db.scalar(
            select(PersonalAccessToken).where(PersonalAccessToken.user_id == user_id)
        )
        assert token.revoked_at is not None and token.wrapped_dk_standard is None
        grant = await db.scalar(select(McpGrant).where(McpGrant.user_id == user_id))
        assert grant.revoked_at is not None
        mcp = await db.scalar(select(McpToken).where(McpToken.grant_id == grant.id))
        assert mcp.revoked_at is not None and mcp.wrapped_dk_standard is None
        # The departed login's own family is untouched.
        own = await db.scalar(
            select(FamilyMemberKey).where(
                FamilyMemberKey.family_id == other["family_id"], FamilyMemberKey.user_id == user_id
            )
        )
        assert own is not None
    # The only remaining holder is the sole holder again: an inbox-only reset stays refused.
    async with appdb.SessionLocal() as db:
        assert await holds.sole_holder_families(db, owner["user_id"]) == {family_id: 1}


async def test_a_wrap_left_by_a_non_member_is_not_a_second_holder(client):
    owner = await register(client, email="sole@example.com", password=PASSWORD)
    other = await register(client, email="gone@example.com", password=PASSWORD)
    await _second_holder(owner, other, member=False)
    async with appdb.SessionLocal() as db:
        assert await holds.sole_holder_families(db, owner["user_id"]) == {owner["family_id"]: 1}


async def test_a_wrap_held_by_a_deactivated_member_is_not_a_second_holder(client):
    owner = await register(client, email="sole-active@example.com", password=PASSWORD)
    other = await register(client, email="deactivated@example.com", password=PASSWORD)
    await _second_holder(owner, other)
    async with appdb.SessionLocal() as db:
        assert await holds.sole_holder_families(db, owner["user_id"]) == {}
        (await db.get(User, other["user_id"])).is_active = False
        await db.commit()
    async with appdb.SessionLocal() as db:
        assert await holds.sole_holder_families(db, owner["user_id"]) == {owner["family_id"]: 1}
