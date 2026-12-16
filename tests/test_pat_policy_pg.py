"""Current-family decisions, witnessed by real PostgreSQL blocking edges."""

import asyncio
import uuid
from contextvars import ContextVar

import pytest
from sqlalchemy import func, select, text

from app import db, deps
from app.api.v1 import api_v1
from app.main import app
from app.models.api_key import PersonalAccessToken
from app.models.family import Membership, Role
from app.models.user import User
from app.security.principal import Principal
from app.services.inbound_mail import retention
from tests.policy_assertions import no_policy_effects
from tests.target_policy_helpers import (  # noqa: F401
    PLAN_OFF,
    hosted_billing_on,
    make_policy_case,
    restore_billing,
)
from tests.test_api_v1 import PASSWORD, _auth

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.asyncio]
participant_session = ContextVar("policy_session", default=None)
participant_name = ContextVar("policy_participant", default=None)


async def _race(pg_race, pg_client, monkeypatch, *, operation, revoke_first, mutation, write=False):
    case = await make_policy_case(pg_client)
    fid = case.denied_family_id
    body = {
        "name": "Policy race",
        "family_id": str(fid),
        "scopes": ["write"],
        "current_password": PASSWORD,
    }
    initial = await pg_client.post("/me/api-tokens", json=body, headers=_auth(case.token))
    assert initial.status_code == 201, initial.text
    pat = initial.json()["token"]
    token_id = uuid.UUID(initial.json()["id"])
    async with db.SessionLocal() as session:
        owner_id = await session.scalar(
            select(Membership.user_id).where(
                Membership.family_id == fid, Membership.role == Role.owner
            )
        )

    winner, loser = ("mutation", "operation") if revoke_first else ("operation", "mutation")
    gate = pg_race.checkpoint("policy-holder")
    gate.start.set()
    arrived = asyncio.Event()
    pids = {}
    original = retention.acquire_family_crypto_lock
    original_read = retention.acquire_family_crypto_read_lock

    async def locked(session, family_id, *, _lock=None, **kwargs):
        name = participant_name.get()
        if name and family_id == fid:
            pids[name] = await session.scalar(text("SELECT pg_backend_pid()"))
            if name == loser:
                arrived.set()
        if _lock is None:
            result = await original(session, family_id, **kwargs)
        else:
            result = await _lock(session, family_id)
        if name == winner and family_id == fid and not gate.arrived.is_set():
            await gate.pause()
        return result

    async def read_locked(session, family_id):
        # /feature-flags freezes its family set SHARED (perf/read-locks); the cut's exclusive
        # lock still serializes with it in both orders.
        return await locked(session, family_id, _lock=original_read)

    monkeypatch.setattr(retention, "acquire_family_crypto_lock", locked)
    monkeypatch.setattr(retention, "acquire_family_crypto_read_lock", read_locked)
    monkeypatch.setattr(deps, "acquire_family_crypto_lock", locked)

    async def session_override():
        session = participant_session.get()
        assert session is not None
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise

    monkeypatch.setitem(app.dependency_overrides, db.get_session, session_override)
    monkeypatch.setitem(api_v1.dependency_overrides, db.get_session, session_override)
    response = None

    async def invoke(name):
        nonlocal response
        if name == loser:
            await gate.arrived.wait()
        async with pg_race.participant(name) as participant:
            session = participant.session
            token = participant_name.set(name)
            scope = participant_session.set(session)
            try:
                if name == "mutation":
                    user = await session.get(User, owner_id)
                    current = deps.CurrentUser(user=user, principal=Principal.user(str(owner_id)))
                    await deps.require_locked_family_access(fid, current, session)
                    await deps.require_family_admin(fid, current, session)
                    member = await session.scalar(
                        select(Membership).where(
                            Membership.family_id == fid, Membership.user_id == case.user_id
                        )
                    )
                    if mutation == "departure":
                        await session.delete(member)
                    else:
                        member.role = Role.viewer
                    await session.commit()
                elif operation == "mint":
                    response = await pg_client.post(
                        "/me/api-tokens", json=body, headers=_auth(case.token)
                    )
                elif operation == "flags":
                    response = await pg_client.get(
                        f"/feature-flags?family_id={fid}", headers=_auth(case.token)
                    )
                elif write:
                    response = await pg_client.post(
                        "/api/v1/measurements",
                        headers=_auth(pat),
                        json={
                            "member_id": str(case.denied_member_id),
                            "metric_type": "weight",
                            "value": 70,
                            "unit": "kg",
                        },
                    )
                else:
                    response = await pg_client.get("/api/v1/members", headers=_auth(pat))
            finally:
                participant_session.reset(scope)
                participant_name.reset(token)

    async def observe():
        await gate.arrived.wait()
        await arrived.wait()
        assert pids[winner] != pids[loser]
        await pg_race.assert_blocked(pids[loser], pids[winner])
        gate.release.set()

    with no_policy_effects(monkeypatch) as effects:
        await pg_race.run(lambda: invoke(winner), lambda: invoke(loser), observe)
        denied = revoke_first and (mutation == "departure" or (operation == "use" and write))
        assert response is not None
        if operation == "use" and write and not revoke_first:
            # _prepare_writer commits the initial metering transaction, then locks
            # and revalidates again. The waiting cut may win that second freeze.
            assert response.status_code in (201, 404), response.text
        else:
            assert response.status_code == (
                404 if denied else 201 if operation == "mint" or write else 200
            ), response.text
        if denied:
            effects.assert_zero()
    async with pg_race.observer() as session:
        row = await session.get(PersonalAccessToken, token_id)
        if denied:
            assert row.last_used_at is None
        if operation == "mint" and not denied:
            scopes = await session.scalar(
                select(PersonalAccessToken.scopes).where(
                    PersonalAccessToken.id == uuid.UUID(response.json()["id"])
                )
            )
            if revoke_first and mutation == "demotion":
                assert all(scope.endswith(":read") for scope in scopes)
        if operation == "flags" and not denied:
            assert response.json()["public_api"] is True
        if operation == "use" and write:
            from app.models.measurement import Measurement

            saved = await session.scalar(
                select(func.count())
                .select_from(Measurement)
                .where(Measurement.member_id == case.denied_member_id)
            )
            assert saved == (1 if response.status_code == 201 else 0)


@pytest.mark.parametrize("revoke_first", [False, True])
@pytest.mark.parametrize("mutation", ["departure", "demotion"])
async def test_pat_mint_serializes_with_membership(
    pg_race, pg_client, monkeypatch, revoke_first, mutation
):
    await _race(
        pg_race,
        pg_client,
        monkeypatch,
        operation="mint",
        revoke_first=revoke_first,
        mutation=mutation,
    )


@pytest.mark.parametrize("revoke_first", [False, True])
@pytest.mark.parametrize("mutation", ["departure", "demotion"])
@pytest.mark.parametrize("write", [False, True])
async def test_pat_use_serializes_with_membership(
    pg_race, pg_client, monkeypatch, revoke_first, mutation, write
):
    await _race(
        pg_race,
        pg_client,
        monkeypatch,
        operation="use",
        revoke_first=revoke_first,
        mutation=mutation,
        write=write,
    )


@pytest.mark.parametrize("revoke_first", [False, True])
async def test_flag_map_uses_current_target_membership(
    pg_race, pg_client, monkeypatch, revoke_first
):
    await _race(
        pg_race,
        pg_client,
        monkeypatch,
        operation="flags",
        revoke_first=revoke_first,
        mutation="departure",
    )


@pytest.mark.parametrize("reason", ["flag_off", PLAN_OFF])
@pytest.mark.parametrize("operation", ["mint", "use", "flags"])
async def test_committed_operator_policy_wins_recheck(
    pg_race, pg_client, monkeypatch, reason, operation
):
    """Operator writes do NOT share the family lock; witness their commit before recheck."""
    from app.models.feature_flag import FeatureFlag
    from app.services.instance_settings import set_setting

    hosted_billing_on(monkeypatch)
    case = await make_policy_case(pg_client)
    fid = case.denied_family_id
    body = {
        "name": "Policy commit",
        "family_id": str(fid),
        "scopes": ["profile:read"],
        "current_password": PASSWORD,
    }
    initial = await pg_client.post("/me/api-tokens", json=body, headers=_auth(case.token))
    assert initial.status_code == 201, initial.text
    pat = initial.json()["token"]
    gate = pg_race.checkpoint("metadata-commit")
    gate.start.set()
    holder_pid = None
    original = retention.acquire_family_crypto_lock

    async def locked(session, family_id, **kwargs):
        nonlocal holder_pid
        result = await original(session, family_id, **kwargs)
        if family_id == fid and holder_pid is None:
            holder_pid = await session.scalar(text("SELECT pg_backend_pid()"))
            await gate.pause()
        return result

    original_read = retention.acquire_family_crypto_read_lock

    async def read_locked(session, family_id):
        nonlocal holder_pid
        result = await original_read(session, family_id)
        if family_id == fid and holder_pid is None:
            holder_pid = await session.scalar(text("SELECT pg_backend_pid()"))
            await gate.pause()
        return result

    monkeypatch.setattr(retention, "acquire_family_crypto_lock", locked)
    monkeypatch.setattr(retention, "acquire_family_crypto_read_lock", read_locked)
    response = None

    async def invoke():
        nonlocal response
        if operation == "mint":
            response = await pg_client.post("/me/api-tokens", json=body, headers=_auth(case.token))
        elif operation == "use":
            response = await pg_client.get("/api/v1/members", headers=_auth(pat))
        else:
            response = await pg_client.get(
                f"/feature-flags?family_id={fid}", headers=_auth(case.token)
            )

    async def change():
        await gate.arrived.wait()
        async with pg_race.participant("operator") as writer:
            assert writer.pid != holder_pid
            if reason == "flag_off":
                row = await writer.session.scalar(
                    select(FeatureFlag).where(FeatureFlag.key == "public_api")
                )
                if row is None:
                    row = FeatureFlag(key="public_api", default_enabled=True)
                    writer.session.add(row)
                row.rules = {"deny": {"families": [str(fid)]}}
            else:
                await set_setting(
                    writer.session, "billing", {"features_disabled": {"free": ["public_api"]}}
                )
            await writer.session.commit()
        gate.release.set()

    with no_policy_effects(monkeypatch) as effects:
        await pg_race.run(invoke, change)
        effects.assert_zero()
    assert response is not None
    if operation == "flags":
        assert response.status_code == 200, response.text
        assert response.json()["public_api"] is False
    else:
        assert response.status_code == 404, response.text
        assert (
            response.json()["error"]["message"] if operation == "use" else response.json()["detail"]
        ) == "feature not available"
    async with pg_race.observer() as session:
        row = await session.get(PersonalAccessToken, uuid.UUID(initial.json()["id"]))
        assert row.last_used_at is None
        assert (
            await session.scalar(
                select(func.count())
                .select_from(PersonalAccessToken)
                .where(PersonalAccessToken.user_id == case.user_id)
            )
            == 1
        )
        # Restore global metadata for the additive migrated test store.
        from sqlalchemy import delete

        await session.execute(delete(FeatureFlag).where(FeatureFlag.key == "public_api"))
        await set_setting(session, "billing", {})
        await session.commit()
