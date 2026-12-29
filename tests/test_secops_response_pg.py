"""What only real Postgres can prove about containment: the lock order under a live sign-in, and
that ending what the account planted waits on family locks only after the user row is free."""

from __future__ import annotations

import asyncio
import contextvars
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.api import breakglass as breakglass_api
from app.config import get_settings
from app.models import AuthSession, RefreshCredential, UserDevice
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.family import FamilyMember, Invitation, Membership, Role
from app.models.report import ProfileShareLink
from app.models.user import User
from app.security.locks import acquire_family_crypto_lock
from app.services import breakglass
from app.services import email_verification as ev
from app.services import sessions as core
from app.services.secops import response
from app.services.secops.actors import console_actor
from app.services.secops.response import lock_user_for_response, secure_account_locked
from app.services.share_link import hash_token
from tests.capability_helpers import open_handle
from tests.connection_code_support import current_for
from tests.pg_races import Checkpoint
from tests.test_auth_session_end import _register
from tests.test_breakglass import _setup
from tests.test_breakglass_release import _grant, _poll, _request
from tests.test_secops_response import MemoryRedis, _ended, _family, _plant
from tests.test_session_enforcement_http import (
    _auth,
    _login,
    _roomy_store_deadline,  # noqa: F401 - autouse: registration is not what is under test
    enforced_mode,  # noqa: F401 - pytest discovers it by import
)

pytestmark = [pytest.mark.pg, pytest.mark.usefixtures("secops_pg_clean", "enforced_mode")]
_BLOCKED = text(
    "SELECT count(*) FROM pg_stat_activity "
    "WHERE datname = current_database() AND cardinality(pg_blocking_pids(pid)) > 0"
)
_held_actor: contextvars.ContextVar[bool] = contextvars.ContextVar("held_actor", default=False)


async def _user_id(email: str) -> UUID:
    async with db.SessionLocal() as session:
        return await session.scalar(select(User.id).where(User.email == email))


async def _secure(user_id: UUID) -> response.SecuredAccount:
    async with db.SessionLocal() as session:
        user = await lock_user_for_response(session, user_id)
        secured = await secure_account_locked(
            session, user, actor=console_actor(uuid4()), alert_id=None, now=datetime.now(UTC)
        )
        await session.commit()
    return secured


async def _live_chains(user_id: UUID) -> int:
    async with db.SessionLocal() as session:
        rows = await session.scalars(
            select(AuthSession.id).where(
                AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None)
            )
        )
        return len(list(rows))


async def _until_blocked(waiter: asyncio.Task) -> None:
    async with db.SessionLocal() as observer:
        while not await observer.scalar(_BLOCKED):
            assert not waiter.done(), "the second party finished instead of waiting"
            # pg_stat_activity is a per-transaction snapshot: end it, or a later wait is unseen.
            await observer.rollback()
            await asyncio.sleep(0.02)


async def _held_then(first, second, monkeypatch, *, hold=lambda _session: True):
    """Runs `first` to the edge of the commit `hold` picks, proves `second` queues behind it, then
    lets go."""
    gate = Checkpoint()
    gate.start.set()
    real_commit = AsyncSession.commit
    spent = False

    async def gated_commit(self):
        nonlocal spent
        if _held_actor.get() and not spent and hold(self):
            spent = True
            await gate.pause()
        return await real_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", gated_commit)

    async def held():
        _held_actor.set(True)
        return await first()

    leading = asyncio.create_task(held())
    trailing = None
    try:
        async with asyncio.timeout(60):
            arrived = asyncio.create_task(gate.arrived.wait())
            await asyncio.wait({leading, arrived}, return_when=asyncio.FIRST_COMPLETED)
            assert gate.arrived.is_set(), "the held party ended without reaching its commit"
            trailing = asyncio.create_task(second())
            await _until_blocked(trailing)
            gate.release.set()
            return await asyncio.gather(leading, trailing)
    finally:
        gate.release.set()
        for task in (leading, trailing):
            if task is not None:
                task.cancel()


async def _assert_nothing_survives(client, user_id: UUID, reply) -> None:
    assert await _live_chains(user_id) == 0
    if reply.status_code == 200:
        me = await client.get("/me", headers=_auth(reply.json()["access_token"]))
        assert me.status_code == 401
    async with db.SessionLocal() as session:
        devices = await session.scalars(select(UserDevice).where(UserDevice.user_id == user_id))
        assert all(device.revoked_at is not None for device in devices)
        envelopes = await session.scalars(
            select(RefreshCredential.retry_envelope)
            .join(AuthSession, AuthSession.id == RefreshCredential.session_id)
            .where(AuthSession.user_id == user_id)
        )
        assert not any(envelopes)


@pytest.mark.parametrize("first", ["secure", "signin"])
async def test_concurrent_secure_and_signin(pg_client, monkeypatch, first):
    email = f"race-{first}-{uuid4().hex}@example.com"
    await _register(pg_client, email, "secops-race-a")
    user_id = await _user_id(email)

    async def signin():
        return await _login(pg_client, email, "secops-race-b")

    async def secure():
        await _secure(user_id)

    if first == "secure":
        # The sign-in passed its password check before the lock, so only the recheck stops it.
        _, reply = await _held_then(secure, signin, monkeypatch)
        assert reply.status_code == 401, reply.text
    else:
        # Sign-in commits once before it issues, so hold the commit that carries the session.
        issued = []
        real_issue = core.create_session_locked

        async def issue(*args, **kwargs):
            result = await real_issue(*args, **kwargs)
            issued.append(result)
            return result

        monkeypatch.setattr(core, "create_session_locked", issue)
        reply, _ = await _held_then(signin, secure, monkeypatch, hold=lambda _session: bool(issued))
        assert reply.status_code == 200, reply.text
    await _assert_nothing_survives(pg_client, user_id, reply)


async def test_free_race_ends_with_no_live_session(pg_client):
    email = f"race-free-{uuid4().hex}@example.com"
    await _register(pg_client, email, "secops-race-a")
    user_id = await _user_id(email)

    async with asyncio.timeout(60):
        reply, _ = await asyncio.gather(_login(pg_client, email, "secops-race-b"), _secure(user_id))

    assert reply.status_code in (200, 401), reply.text
    await _assert_nothing_survives(pg_client, user_id, reply)


async def test_email_link_in_flight_finds_no_challenge(pg_client, monkeypatch):
    email = f"race-link-{uuid4().hex}@example.com"
    await _register(pg_client, email, "secops-race-a")
    user_id = await _user_id(email)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    async with db.SessionLocal() as session:
        issued = await ev.issue_challenge(
            session,
            purpose=ev.ChallengePurpose.change,
            email=f"thief-{uuid4().hex}@example.net",
            user_id=user_id,
        )
        await session.commit()

    async def secure():
        await _secure(user_id)

    # The mailed link was opened (a held handle) before the account was secured;
    # its explicit confirmation is what queues behind the lock.
    handle = await open_handle(pg_client, "verify_email", issued.link_token)

    async def link():
        return await pg_client.post(
            "/capabilities/verify_email/confirm",
            json={},
            headers={"X-Capability-Handle": handle},
        )

    _, reply = await _held_then(secure, link, monkeypatch)

    assert reply.status_code == 400, reply.text
    async with db.SessionLocal() as session:
        assert (await session.get(User, user_id)).email == email


async def test_the_lock_is_for_update_against_a_key_share_holder(pg_client):
    """Only FOR UPDATE queues behind FOR KEY SHARE, the lock an in-flight FK insert holds. SQLAlchemy
    spells FOR NO KEY UPDATE `key_share=True`, which would walk straight past it."""
    email = f"lock-{uuid4().hex}@example.com"
    await _register(pg_client, email, "secops-lock-a")
    user_id = await _user_id(email)

    async with db.SessionLocal() as holder:
        await holder.execute(
            select(User.id).where(User.id == user_id).with_for_update(read=True, key_share=True)
        )
        waiter = asyncio.create_task(_secure(user_id))
        try:
            async with asyncio.timeout(30):
                await _until_blocked(waiter)
        finally:
            await holder.rollback()
    async with asyncio.timeout(30):
        await waiter


async def _planted_case(client, prefix: str):
    suffix = uuid4().hex
    mine = await _register(client, f"{prefix}-{suffix}@example.com", "secops-planted-a")
    theirs = await _register(client, f"{prefix}-other-{suffix}@example.com", "secops-planted-b")
    user_id = await _user_id(f"{prefix}-{suffix}@example.com")
    other_id = await _user_id(f"{prefix}-other-{suffix}@example.com")
    family_id, member_id = await _family(client, mine["access_token"])
    other_family, other_member = await _family(client, theirs["access_token"])
    planted = await _plant(family_id, member_id, user_id, other_id, other_family)
    kept = await _plant(other_family, other_member, other_id, user_id, family_id)
    return user_id, family_id, planted, kept


async def test_planted_access_ends_on_postgres(pg_client):
    user_id, _, planted, kept = await _planted_case(pg_client, "planted-pg")

    ended = await response.after_secure(MemoryRedis(), await _secure(user_id))

    assert ended == response.PlantedEnded(
        document_links=1,
        report_links=1,
        intake_links=1,
        connection_codes=1,
        claim_grants=1,
        invitations=1,
        schedules_paused=1,
        emergency_grants=1,
    )
    for kind, row_id in planted.items():
        assert await _ended(kind, row_id), kind
    for kind, row_id in kept.items():
        assert not await _ended(kind, row_id), kind


async def test_planted_access_waits_on_the_family_lock_with_the_user_row_free(pg_client):
    """A schedule send or an invitation accept holds the family lock. Securing queues behind it
    only after its own commit, so the user row it locked is free while it waits."""
    user_id, family_id, planted, _ = await _planted_case(pg_client, "planted-lock")
    secured = await _secure(user_id)

    async with db.SessionLocal() as holder:
        await acquire_family_crypto_lock(holder, family_id, blocking=True)
        waiter = asyncio.create_task(response.after_secure(MemoryRedis(), secured))
        try:
            async with asyncio.timeout(30):
                await _until_blocked(waiter)
            await holder.execute(
                select(User.id).where(User.id == user_id).with_for_update(nowait=True)
            )
            assert not await _ended("invitation", planted["invitation"])
        finally:
            await holder.rollback()
    async with asyncio.timeout(30):
        ended = await waiter
    assert (ended.invitations, ended.schedules_paused, ended.failed) == (1, 1, False)
    for kind, row_id in planted.items():
        assert await _ended(kind, row_id), kind


async def test_a_first_plant_racing_the_secure_is_still_ended(pg_client):
    """A create that passed its session check before the secure committed can land after it. It
    holds the family lock while it does, so securing waits on every family the account is in, not
    only those that already held something it planted."""
    suffix = uuid4().hex
    email = f"planted-race-{suffix}@example.com"
    registered = await _register(pg_client, email, "secops-planted-race")
    user_id = await _user_id(email)
    family_id, _ = await _family(pg_client, registered["access_token"])
    secured = await _secure(user_id)

    async with db.SessionLocal() as creator:
        await acquire_family_crypto_lock(creator, family_id, blocking=True)
        waiter = asyncio.create_task(response.after_secure(MemoryRedis(), secured))
        try:
            async with asyncio.timeout(30):
                await _until_blocked(waiter)
            invitation = Invitation(
                family_id=family_id,
                invited_by_user_id=user_id,
                email="late@example.com",
                role=Role.member,
                token=hash_token(uuid4().hex),
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
            creator.add(invitation)
            await creator.commit()
        finally:
            await creator.rollback()
    async with asyncio.timeout(30):
        ended = await waiter
    assert (ended.invitations, ended.failed) == (1, False)
    assert await _ended("invitation", invitation.id)


def _pause_after_the_session_check(monkeypatch, module) -> Checkpoint:
    """The next request that passes its session check under the family locks waits there."""
    gate = Checkpoint()
    gate.start.set()
    checked = module.refresh_current_user

    async def pause(session, current):
        fresh = await checked(session, current)
        await gate.pause()
        return fresh

    monkeypatch.setattr(module, "refresh_current_user", pause)
    return gate


async def _secured_during(gate: Checkpoint, write, user_id: UUID):
    """Secures the account while its write holds the family locks, then lets the write land."""
    writing = asyncio.create_task(write)
    async with asyncio.timeout(60):
        await gate.arrived.wait()
        secured = await _secure(user_id)
        ending = asyncio.create_task(response.after_secure(MemoryRedis(), secured))
        await _until_blocked(ending)
        gate.release.set()
        return await writing, await ending


@pytest.mark.usefixtures("patient_hsm")
async def test_an_emergency_link_released_while_the_account_is_secured_is_ended(
    pg_client, monkeypatch
):
    """The link lands in the granting family, where the receiver is not a member."""
    tag = f"race-{uuid4().hex}"
    owner_tok, owner_fid, member_id, asker_tok, _, conn_id = await _setup(pg_client, tag)
    await _grant(pg_client, owner_tok, owner_fid, member_id, conn_id, delay_hours=0)
    await _request(pg_client, asker_tok, conn_id, member_id)
    receiver = await _user_id(f"grantee-{tag}@example.com")
    gate = _pause_after_the_session_check(monkeypatch, breakglass)

    [released], ended = await _secured_during(gate, _poll(pg_client, asker_tok, conn_id), receiver)

    assert released["status"] == "released"
    assert (ended.report_links, ended.failed) == (1, False)
    async with db.SessionLocal() as session:
        request = await session.get(BreakGlassRequest, UUID(released["id"]))
        link = await session.get(ProfileShareLink, request.released_link_id)
        assert request.received_by_user_id == receiver and link.revoked_at is not None


@pytest.mark.usefixtures("patient_hsm")
async def test_an_emergency_grant_created_while_the_account_is_secured_is_ended(
    pg_client, monkeypatch
):
    tag = f"grant-race-{uuid4().hex}"
    owner_tok, owner_fid, member_id, _, _, conn_id = await _setup(pg_client, tag)
    creator = await _user_id(f"owner-{tag}@example.com")
    gate = _pause_after_the_session_check(monkeypatch, breakglass_api)
    created = pg_client.post(
        f"/families/{owner_fid}/break-glass-grants",
        json={"member_id": member_id, "connection_id": conn_id, "delay_hours": 0},
        headers=_auth(owner_tok),
    )

    reply, ended = await _secured_during(gate, created, creator)

    assert reply.status_code == 201, reply.text
    assert (ended.emergency_grants, ended.failed) == (1, False)
    async with db.SessionLocal() as session:
        assert not (await session.get(BreakGlassGrant, UUID(reply.json()["id"]))).active


@pytest.mark.usefixtures("patient_hsm")
async def test_an_emergency_request_made_while_the_account_is_secured_is_cancelled(
    pg_client, monkeypatch
):
    tag = f"ask-race-{uuid4().hex}"
    owner_tok, owner_fid, member_id, asker_tok, _, conn_id = await _setup(pg_client, tag)
    await _grant(pg_client, owner_tok, owner_fid, member_id, conn_id, delay_hours=0)
    asker = await _user_id(f"grantee-{tag}@example.com")
    gate = _pause_after_the_session_check(monkeypatch, breakglass)

    request_id, ended = await _secured_during(
        gate, _request(pg_client, asker_tok, conn_id, member_id), asker
    )

    assert (ended.emergency_requests, ended.failed) == (1, False)
    async with db.SessionLocal() as session:
        request = await session.get(BreakGlassRequest, UUID(request_id))
        assert request.status == "cancelled"
        # The recovery service never times the same keys twice, so the grant asks for new ones.
        assert (await session.get(BreakGlassGrant, request.grant_id)).epoch_released


@pytest.mark.usefixtures("patient_hsm")
async def test_a_release_to_another_admin_during_the_cancel_loses_its_link(pg_client, monkeypatch):
    """The other admin's session is fine, so their poll can release the secured account's request
    while the cancel waits for the family locks. The link then ends instead."""
    tag = f"other-admin-{uuid4().hex}"
    owner_tok, owner_fid, member_id, asker_tok, grantee_fid, conn_id = await _setup(pg_client, tag)
    await _grant(pg_client, owner_tok, owner_fid, member_id, conn_id, delay_hours=0)
    await _request(pg_client, asker_tok, conn_id, member_id)
    asker = await _user_id(f"grantee-{tag}@example.com")
    other_mail = f"co-{tag}@example.com"
    await _register(pg_client, other_mail, "secops-other-admin")
    other = await _user_id(other_mail)
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=other, family_id=UUID(grantee_fid), role=Role.admin))
        await session.commit()
        request = await session.scalar(
            select(BreakGlassRequest).where(BreakGlassRequest.requested_by_user_id == asker)
        )
    gate = _pause_after_the_session_check(monkeypatch, breakglass)

    async def release() -> None:
        async with db.SessionLocal() as session:
            await breakglass.resolve_request(
                session,
                req=await session.get(BreakGlassRequest, request.id),
                current=await current_for(session, other),
            )
            await session.commit()

    _, ended = await _secured_during(gate, release(), asker)

    assert (ended.emergency_requests, ended.report_links, ended.failed) == (0, 1, False)
    async with db.SessionLocal() as session:
        row = await session.get(BreakGlassRequest, request.id)
        assert (row.status, row.received_by_user_id) == ("released", other)
        link = await session.get(ProfileShareLink, row.released_link_id)
        assert link.revoked_at is not None


@pytest.mark.usefixtures("patient_hsm")
async def test_emergency_access_changed_while_the_account_is_secured_is_listed(
    pg_client, monkeypatch
):
    tag = f"edit-race-{uuid4().hex}"
    owner_tok, owner_fid, member_id, _, _, conn_id = await _setup(pg_client, tag)
    grant_id = UUID(await _grant(pg_client, owner_tok, owner_fid, member_id, conn_id))
    editor = await _user_id(f"owner-{tag}@example.com")
    async with db.SessionLocal() as session:
        (await session.get(BreakGlassGrant, grant_id)).created_by_user_id = None
        await session.commit()
    started = datetime.now(UTC)
    gate = _pause_after_the_session_check(monkeypatch, breakglass_api)
    edited = pg_client.patch(
        f"/families/{owner_fid}/break-glass-grants/{grant_id}",
        json={"link_expires_days": 3},
        headers=_auth(owner_tok),
    )

    reply, ended = await _secured_during(gate, edited, editor)

    assert reply.status_code == 200, reply.text
    [change] = ended.emergency_changes
    assert (change.grant_id, change.state, ended.failed) == (grant_id, "on", False)
    assert change.changed_at >= started


@pytest.mark.usefixtures("patient_hsm")
@pytest.mark.parametrize("lost", ["session", "role"])
async def test_a_waiting_delete_checks_the_session_and_the_role_again(pg_client, lost):
    """The delete waited for the family's locks while the account was secured or demoted."""
    tag = f"delete-race-{uuid4().hex}"
    owner_tok, owner_fid, member_id, _, _, conn_id = await _setup(pg_client, tag)
    grant_id = UUID(await _grant(pg_client, owner_tok, owner_fid, member_id, conn_id))
    owner = await _user_id(f"owner-{tag}@example.com")
    async with db.SessionLocal() as holder:
        await acquire_family_crypto_lock(holder, UUID(owner_fid), blocking=True)
        deleting = asyncio.create_task(
            pg_client.delete(
                f"/families/{owner_fid}/break-glass-grants/{grant_id}", headers=_auth(owner_tok)
            )
        )
        try:
            async with asyncio.timeout(30):
                await _until_blocked(deleting)
            if lost == "session":
                await _secure(owner)
            else:
                async with db.SessionLocal() as session:
                    await session.execute(
                        update(Membership)
                        .where(Membership.user_id == owner)
                        .values(role=Role.viewer)
                    )
                    await session.execute(
                        update(FamilyMember)
                        .where(FamilyMember.id == UUID(member_id))
                        .values(user_id=None)
                    )
                    await session.commit()
        finally:
            await holder.rollback()
    async with asyncio.timeout(30):
        assert (await deleting).status_code == (401 if lost == "session" else 404)
    async with db.SessionLocal() as session:
        assert await session.get(BreakGlassGrant, grant_id) is not None
