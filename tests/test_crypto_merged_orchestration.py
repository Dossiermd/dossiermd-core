"""Runtime witnesses for owners merged after the original crypto inventory.

The local checks observe SQL ordering and real effects. Blocking/reload claims
are exercised separately by the PostgreSQL cases below.
"""

import asyncio
import datetime
import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db, deps
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.connection import UnitConnection
from app.models.family import Membership, Role
from app.models.member_link import MemberLink
from app.models.record import MedicalRecord
from app.models.report import ProfileShareLink
from app.models.user import User
from app.security.locks import acquire_family_crypto_locks
from app.security.principal import Principal
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.crypto_write_cases import WRITE_CASES, assert_cells_current, seed_crypto_family

pytestmark = pytest.mark.security_foundation


async def test_catalog_writer_case_executes_repair(db_session, monkeypatch):
    from app.services import condition_catalog_repair as repair

    case = next((case for case in WRITE_CASES if case.name == "catalog-repair"), None)
    assert case is not None, "catalog repair needs its own executed writer case"
    seed = await seed_crypto_family(db_session)
    await case.prepare(db_session, seed)
    await db_session.commit()
    applied = []
    original = repair.apply_catalog_record_repair

    async def observe(session, record, cipher, principal):
        changed = await original(session, record, cipher, principal)
        applied.append((record.id, changed))
        return changed

    monkeypatch.setattr(repair, "apply_catalog_record_repair", observe)
    cells = await case.run(db_session, seed)
    assert applied == [(seed.rows["catalog-record"], True)]
    assert cells[0].expected_plaintext == (
        b'{"code": "Z91.018", "display": "Tree nut allergy", "extra": "preserved"}'
    )
    await db_session.commit()
    await assert_cells_current(db_session, seed.family_id, cells)


@pytest.mark.usefixtures("configured_connectors")
@pytest.mark.parametrize("replacement", ["actor", "credentials"])
async def test_integration_actor_refuses_reconnect_during_lock_discovery(
    db_session, monkeypatch, replacement
):
    from app.models.integration import Integration
    from app.services import integration_authority, oauth_health, profile_sync
    from tests.test_connector_crypto_phases import seed_integration

    integration = await seed_integration(db_session)
    original_lock = profile_sync.lock_profile_families

    async def reconnect_then_lock(session, **kwargs):
        # A separate committed reconnect lands after the owner captured its grant.
        async with AsyncSession(session.bind, expire_on_commit=False) as other:
            await acquire_family_crypto_locks(other, {integration.family_id})
            row = await other.get(Integration, integration.id)
            if replacement == "actor":
                user = User(
                    id=uuid.uuid4(),
                    email=f"{uuid.uuid4()}@example.com",
                    display_name="Replacement actor",
                    password_hash="unused",
                )
                other.add(user)
                await other.flush()
                other.add(Membership(family_id=row.family_id, user_id=user.id, role=Role.owner))
                row.connected_by_user_id = user.id
            else:
                await oauth_health.store_bundle(
                    other, row, {"access_token": "replacement"}, Principal.worker("test")
                )
            await other.commit()
        return await original_lock(session, **kwargs)

    monkeypatch.setattr(profile_sync, "lock_profile_families", reconnect_then_lock)
    assert await integration_authority.lock_integration_actor(db_session, integration) is None
    await db_session.commit()
    # The new grant is independently authorized; refusal must bind the old captured grant.
    assert (
        await integration_authority.current_integration_actor(db_session, integration) is not None
    )
    assert integration.status == "active" and integration.last_error is None


@contextmanager
def family_before_rows(session, families):
    """Observe actual ORM row-lock SQL, including locks on unencrypted authority."""
    seen = []

    def observe(state):
        if getattr(state.statement, "_for_update_arg", None) is not None:
            assert families <= set(session.info.get("family_crypto_locks", {})), (
                "target row lock preceded the complete family lock set"
            )
            seen.append(state.statement)

    event.listen(session.sync_session, "do_orm_execute", observe)
    try:
        yield seen
    finally:
        event.remove(session.sync_session, "do_orm_execute", observe)


async def owner_case(client, operation):
    from app.api import links, records
    from app.services import breakglass
    from tests.test_breakglass import _auth, _grant_for_request, _setup
    from tests.test_condition_catalog_repair import seed_legacy_records
    from tests.test_records_tree import _ctx

    tag = uuid.uuid4().hex
    if operation == "catalog-action":
        token, fid, mid = await _ctx(client, f"catalog-{tag}@example.com")
        fid = uuid.UUID(fid)
        [target_id] = await seed_legacy_records(fid, uuid.UUID(mid), private=True)
        families = {fid}
    elif operation == "link-remove":
        token, fid, mid, _, other, cid = await _setup(client, tag)
        fid = uuid.UUID(fid)
        families = {fid, uuid.UUID(other)}
        proposal = await client.post(
            f"/connections/{cid}/links", headers=_auth(token), json={"member_id": mid}
        )
        assert proposal.status_code == 201, proposal.text
        target_id = uuid.UUID(proposal.json()["id"])
    else:
        gid, fid, mid, token, cid = await _grant_for_request(client, tag)
        gid, fid, cid = uuid.UUID(gid), uuid.UUID(fid), uuid.UUID(cid)
        async with db.SessionLocal() as session:
            connection = await session.get(UnitConnection, cid)
            families = {connection.requester_family_id, connection.addressee_family_id}
        if operation == "breakglass-resolve":
            response = await client.post(
                f"/connections/{cid}/break-glass",
                headers=_auth(token),
                json={"member_id": mid},
            )
            assert response.status_code == 201, response.text
            target_id = uuid.UUID(response.json()["id"])
            async with db.SessionLocal() as session:
                row = await session.get(BreakGlassRequest, target_id)
                row.veto_deadline = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
                await session.commit()
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])

    async def invoke(session):
        current = deps.CurrentUser(await session.get(User, uid), Principal.user(str(uid)))
        try:
            if operation == "catalog-action":
                # Retain the pre-wait instance, and execute the route's real dependency chain.
                cached = await session.get(MedicalRecord, target_id)
                await deps.require_locked_family_access(fid, current, session)
                await deps.require_locked_family_member(fid, current, session)
                result = await records.repair_catalog_record(fid, target_id, current, session, None)
                assert cached.id == result.id
                return result.code
            if operation == "link-remove":
                result = await links.remove_link(target_id, current, session, None)
                return result.status
            if operation == "breakglass-request":
                # These are deliberately loaded before the service waits for its family lock.
                grant = await session.get(BreakGlassGrant, gid)
                connection = await session.get(UnitConnection, cid)
                result = await breakglass.create_request(
                    session,
                    connection=connection,
                    grant=grant,
                    requested_by_user_id=uid,
                    reason="Synthetic emergency",
                )
            else:
                request = await session.get(BreakGlassRequest, target_id)
                result, raw = await breakglass.resolve_request(session, req=request)
                assert bool(raw) is (result.status == "released")
            await session.commit()
            return result.status
        except HTTPException as exc:
            await session.rollback()
            return exc.status_code

    async def cut(session):
        if operation.startswith("breakglass"):
            (await session.get(BreakGlassGrant, gid)).active = False
        else:
            membership = await session.scalar(
                select(Membership).where(Membership.family_id == fid, Membership.user_id == uid)
            )
            membership.role = Role.viewer
        await session.flush()

    async def check(session, *, refused):
        if operation == "catalog-action":
            row = await session.get(MedicalRecord, target_id)
            assert row.content_version == (7 if refused else 8)
        elif operation == "link-remove":
            row = await session.get(MemberLink, target_id)
            assert row.status == ("pending" if refused else "removed")
        else:
            requests = list(
                await session.scalars(
                    select(BreakGlassRequest).where(BreakGlassRequest.grant_id == gid)
                )
            )
            assert len(requests) == (0 if refused and operation == "breakglass-request" else 1)
            releases = await session.scalar(
                select(func.count())
                .select_from(ProfileShareLink)
                .where(ProfileShareLink.family_id == fid)
            )
            assert releases == int(operation == "breakglass-resolve" and not refused)

    expected, refused = {
        "catalog-action": ("Z91.018", 403),
        "link-remove": ("removed", 404),
        "breakglass-request": ("pending", 404),
        "breakglass-resolve": ("released", "cancelled"),
    }[operation]
    return SimpleNamespace(
        families=families,
        invoke=invoke,
        cut=cut,
        check=check,
        expected=expected,
        refused=refused,
    )


OPERATIONS = ("link-remove", "breakglass-request", "breakglass-resolve", "catalog-action")


@pytest.mark.parametrize("operation", OPERATIONS)
async def test_merged_owner_locks_families_before_target_rows(client, operation):
    case = await owner_case(client, operation)
    async with db.SessionLocal() as session:
        with family_before_rows(session, case.families) as row_locks:
            assert await case.invoke(session) == case.expected
        assert row_locks, "scenario must execute the owner's target row lock"
    async with db.SessionLocal() as observer:
        await case.check(observer, refused=False)


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("operation", OPERATIONS)
async def test_merged_owner_waits_for_family_then_rechecks_authority(pg_client, pg_race, operation):
    case = await owner_case(pg_client, operation)
    async with (
        pg_race.participant("authority-cut") as holder,
        pg_race.participant("merged-owner") as waiter,
    ):
        await acquire_family_crypto_locks(holder.session, case.families)
        await case.cut(holder.session)
        arrived = asyncio.Event()

        async def invoke():
            arrived.set()
            with family_before_rows(waiter.session, case.families):
                return await case.invoke(waiter.session)

        async def witness():
            await arrived.wait()
            await pg_race.assert_blocked(waiter.pid, holder.pid)
            # The wait is on family authority, before any target row can be held.
            await holder.session.commit()

        result, _ = await pg_race.run(invoke, witness)
        assert result == case.refused
    async with pg_race.observer() as observer:
        await case.check(observer, refused=True)
