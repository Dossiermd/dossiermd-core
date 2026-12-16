"""Ordinary PG fixture admission wiring; these tests make no PostgreSQL lock claims."""

from __future__ import annotations

import inspect
import uuid
from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from app import db
from app.deps import get_redis
from app.main import app
from app.models.email_challenge import EmailChallenge
from app.models.family import Invitation, InvitationStatus, Membership
from app.services.ratelimit import invitation_attempt_limit, network_rate_limit
from tests import conftest
from tests.test_auth_step_up import MemoryRedis
from tests.test_creator_access_pg import (
    _accept,
    _accept_proof,
    _departed_invitee,
    _email,
    _join_offer,
)
from tests.test_viewer_permissions import _auth, _ctx


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["closure", "discovery"])
async def test_creator_lock_setup_delivers_bound_proofs_without_exhausting_mail(
    client, mail, scenario
):
    # Exercise the PG scenarios' setup and real HTTP proofs without claiming
    # SQLite proves their lock ordering. Admission and mail remain capped.
    store = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    owner, family, _ = await _ctx(client, _email("setup-owner"))
    email = _email("setup-invitee")
    invitee, user_id = await _departed_invitee(client, mail, owner, family, email)
    if scenario == "discovery":
        other_owner, other_family, _ = await _ctx(client, _email("setup-other-owner"))
        pending = await _join_offer(client, other_owner, other_family, email)
        pending_proof = await _accept_proof(client, mail, pending, email, _auth(invitee))
    offer = await _join_offer(client, owner, family, email)
    proof = await _accept_proof(client, mail, offer, email, _auth(invitee))
    accepted = await _accept(client, _auth(invitee), proof)
    assert accepted.status_code == 200, accepted.text
    if scenario == "discovery":
        # A product-rule conflict must leave this delivered code usable on retry;
        # neither attempt starts another challenge or consumes a proof guess.
        for _ in range(2):
            refused = await _accept(client, _auth(invitee), pending_proof)
            assert refused.status_code == 409, refused.text
        async with db.SessionLocal() as session:
            challenge = await session.get(EmailChallenge, uuid.UUID(pending_proof["challenge_id"]))
            assert challenge.attempts == 0 and challenge.consumed_at is None
            assert challenge.payload is not None
            invitation = await session.scalar(
                select(Invitation).where(Invitation.token == challenge.payload["token_hash"])
            )
            assert invitation.status == InvitationStatus.pending
    async with db.SessionLocal() as session:
        assert list(
            await session.scalars(
                select(Membership.family_id).where(Membership.user_id == uuid.UUID(user_id))
            )
        ) == [uuid.UUID(family)]


@pytest.fixture
def ordinary_pg_fixture(monkeypatch, configured_parser_client, memory_auth_policy):
    # No DB operations: exercise the fixture's transport/store selection without
    # claiming SQLite proves PostgreSQL races, and never connect a synthetic DSN.
    monkeypatch.setenv("DM_TEST_DATABASE_URL", "postgresql+asyncpg://test/disposable")
    monkeypatch.setattr(
        conftest, "create_async_engine", lambda _: create_async_engine("sqlite+aiosqlite://")
    )
    pg_fixture = asynccontextmanager(inspect.unwrap(conftest.pg_client))
    return lambda: pg_fixture(configured_parser_client, memory_auth_policy)


@pytest.mark.asyncio
async def test_pg_fixture_restores_dependencies_when_a_scenario_fails(ordinary_pg_fixture):
    previous = db.SessionLocal
    try:
        with pytest.raises(RuntimeError, match="scenario failed"):
            async with ordinary_pg_fixture():
                raise RuntimeError("scenario failed")
        assert db.SessionLocal is previous
        assert not app.dependency_overrides
    finally:
        # A failing regression must not contaminate the tests that follow it.
        db.SessionLocal = previous
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_pg_scenarios_do_not_share_the_invitation_network_budget(ordinary_pg_fixture):
    store = MemoryRedis()
    requests = []
    for _ in range(2):
        async with ordinary_pg_fixture() as client:
            request = Request({"type": "http", "client": client._transport.client})
            requests.append(request)
            # Each scenario owns its allowance, even if the preceding one spent
            # all 60 network admissions. No budget key is deleted or reset.
            for _ in range(60):
                await network_rate_limit(
                    store, request, "invitation", limit=60, window_seconds=60, fail_closed=True
                )
            with pytest.raises(HTTPException) as refused:
                await network_rate_limit(
                    store, request, "invitation", limit=60, window_seconds=60, fail_closed=True
                )
            assert refused.value.status_code == 429
    for request in requests:
        with pytest.raises(HTTPException) as refused:
            await network_rate_limit(
                store, request, "invitation", limit=60, window_seconds=60, fail_closed=True
            )
        assert refused.value.detail["code"] == "invitation_limit"


@pytest.mark.asyncio
async def test_pg_without_redis_uses_capped_scenario_local_admission(
    ordinary_pg_fixture, monkeypatch
):
    monkeypatch.delenv("DM_TEST_REDIS_URL", raising=False)
    for _ in range(2):
        async with ordinary_pg_fixture() as client:
            request = Request(
                {
                    "type": "http",
                    "path": "/invitations/accept/start",
                    "headers": [],
                    "client": client._transport.client,
                }
            )
            store = app.dependency_overrides[get_redis](request)
            # One recipient across three different invitations; a fourth start
            # must still be refused. A fresh fixture gets a fresh local store.
            for _ in range(3):
                await invitation_attempt_limit(
                    store, uuid.uuid4(), stage="start", email="recipient@example.com"
                )
            with pytest.raises(HTTPException) as refused:
                await invitation_attempt_limit(
                    store, uuid.uuid4(), stage="start", email="RECIPIENT@example.com"
                )
            assert refused.value.status_code == 429
            assert refused.value.detail["code"] == "invitation_limit"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/invitations/lookup", "/auth/register", "/auth/login"])
async def test_pg_explicit_redis_failure_never_falls_back(ordinary_pg_fixture, monkeypatch, path):
    from redis.asyncio import Redis

    class UnavailableRedis:
        async def eval(self, *args):
            raise ConnectionError("scratch store unavailable")

        async def aclose(self):
            pass

    store = UnavailableRedis()
    monkeypatch.setenv("DM_TEST_REDIS_URL", "redis://test/15")
    monkeypatch.setattr(Redis, "from_url", lambda _: store)
    async with ordinary_pg_fixture() as client:
        request = Request(
            {
                "type": "http",
                "path": path,
                "app": app,
                "headers": [],
                "client": client._transport.client,
            }
        )
        selected = app.dependency_overrides[get_redis](request)
        assert selected is store
        with pytest.raises(HTTPException) as refused:
            await network_rate_limit(
                selected, request, "invitation", limit=60, window_seconds=60, fail_closed=True
            )
        assert refused.value.status_code == 503
        assert refused.value.detail["code"] == "security_store_unavailable"
