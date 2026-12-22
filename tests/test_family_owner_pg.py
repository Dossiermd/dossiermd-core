"""Two operators choosing different members at once still make exactly one owner."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import func, select

import app.db as appdb
from app.models.family import Membership, Role
from app.services import family_owner
from tests.test_family_owner import _ownerless

pytestmark = [pytest.mark.pg, pytest.mark.security_foundation, pytest.mark.asyncio]


async def test_concurrent_assignments_make_one_owner(pg_client):
    # The PostgreSQL suites share one database, so the addresses are this run's own.
    run = uuid.uuid4().hex
    family = await _ownerless(pg_client, f"anna-{run}@example.com", f"ben-{run}@example.com")

    async def assign(membership_id) -> str:
        async with appdb.SessionLocal() as session:
            try:
                await family_owner.assign_owner(
                    session, family_id=family.id, membership_id=membership_id, actor_id="cli"
                )
            except family_owner.OwnerRefused as exc:
                return exc.code
            await session.commit()
            return "assigned"

    outcomes = await asyncio.gather(assign(family.anna_membership), assign(family.ben_membership))
    assert sorted(outcomes) == ["assigned", "family_has_owner"]
    async with appdb.SessionLocal() as session:
        owners = await session.scalar(
            select(func.count())
            .select_from(Membership)
            .where(Membership.family_id == family.id, Membership.role == Role.owner)
        )
    assert owners == 1
