"""A genuine claim wins before a managed-person move can stage KMS/archive work."""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text

from app.api import units as units_api
from app.models.erasure import ErasureRequest
from app.models.family import FamilyMember, Membership
from app.security.locks import acquire_family_crypto_lock
from app.services import moveout, units
from tests.claim_helpers import claim_case, issue_grant, person_url
from tests.erasure_helpers import _auth

pytestmark = [pytest.mark.asyncio, pytest.mark.pg, pytest.mark.pg_race]


@pytest.mark.parametrize("claim_before_lookup", [False, True])
async def test_claim_wins_before_moveout_staging(
    pg_race, pg_client, mail, monkeypatch, claim_before_lookup
):
    case = await claim_case(pg_client, mail)
    grant = await issue_grant(pg_client, case)
    family_id, member_id = uuid.UUID(case["fid"]), uuid.UUID(case["mid"])
    lookup = pg_race.checkpoint("move-lookup")
    claim_lock = pg_race.checkpoint("claim-lock")
    holder_ready = asyncio.Event()
    state = {}
    original_get = units_api.get_member
    original_lock = units.acquire_family_crypto_lock

    async def paused_lookup(session, fid, mid, **kwargs):
        if claim_before_lookup:
            await lookup.pause()
        member = await original_get(session, fid, mid, **kwargs)
        if not claim_before_lookup:
            assert member.user_id is None
            await lookup.pause()
        return member

    async def observed_claim_lock(session, fid, **kwargs):
        state["claim_pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
        claim_lock.arrived.set()
        return await original_lock(session, fid, **kwargs)

    kms_work = AsyncMock(side_effect=AssertionError("claim won before KMS staging"))
    archive_work = AsyncMock(side_effect=AssertionError("claim won before archive staging"))
    monkeypatch.setattr(units_api, "get_member", paused_lookup)
    monkeypatch.setattr(units, "acquire_family_crypto_lock", observed_claim_lock)
    monkeypatch.setattr(moveout, "prepare_recovery_wrap", kms_work)
    monkeypatch.setattr(moveout, "build_portable_archive", archive_work)
    lookup.start.set()

    async def move_request():
        return await pg_client.post(
            person_url(case) + "/move-out",
            headers=_auth(case["owner"]),
            json={
                "retention": "placeholder",
                "create_connection": False,
                "password": "correct horse battery staple",
            },
        )

    async def claim_request():
        await lookup.arrived.wait()
        await holder_ready.wait()
        return await pg_client.post(
            person_url(case) + "/claim-self",
            headers=_auth(case["claimant"]),
            json={"grant_token": grant["token"]},
        )

    async def coordinate():
        async with pg_race.participant("holder") as holder:
            await acquire_family_crypto_lock(holder.session, family_id, blocking=True)
            holder_ready.set()
            await claim_lock.arrived.wait()
            await pg_race.assert_blocked(state["claim_pid"], holder.pid)
            await holder.session.commit()
        # Observe the committed identity through a third connection before releasing
        # the stale managed-person read. No timing sleep is evidence of a winner.
        async with pg_race.observer() as observer:
            while True:
                owner = await observer.scalar(
                    select(FamilyMember.user_id).where(FamilyMember.id == member_id)
                )
                await observer.rollback()
                if owner == uuid.UUID(case["uid"]):
                    break
                await asyncio.sleep(0)
        lookup.release.set()

    moved, claimed, _ = await pg_race.run(move_request, claim_request, coordinate)
    assert claimed.status_code == 200, claimed.text
    assert moved.status_code == (409 if claim_before_lookup else 422), moved.text
    if claim_before_lookup:
        assert moved.json()["detail"]["code"] == "person_has_login"
    else:
        assert moved.json()["detail"] == "member has no login to move out to"
    kms_work.assert_not_awaited()
    archive_work.assert_not_awaited()
    async with pg_race.observer() as observer:
        assert (await observer.get(FamilyMember, member_id)).user_id == uuid.UUID(case["uid"])
        assert await observer.scalar(
            select(Membership.id).where(
                Membership.family_id == family_id, Membership.user_id == uuid.UUID(case["uid"])
            )
        )
        assert not await observer.scalar(
            select(ErasureRequest.id).where(ErasureRequest.target_member_id == member_id)
        )
