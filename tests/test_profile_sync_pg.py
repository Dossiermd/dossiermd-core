"""Transaction proofs. SQLite is never evidence for these ordering claims."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import uuid
from contextvars import ContextVar
from dataclasses import dataclass

import pytest
from fastapi import HTTPException
from sqlalchemy import event, func, select, text
from sqlalchemy.orm import Session

import app.db as db
from app import deps
from app.api import units
from app.deps import CurrentUser
from app.models.family import FamilyMember, Membership, Role
from app.models.import_run import ImportRun
from app.models.integration import Integration
from app.models.measurement import Measurement
from app.models.user import User
from app.schemas import MembershipUpdate
from app.security.grant_context import with_vault_bundle
from app.security.principal import Principal
from app.services.inbound_mail import retention
from app.services.measurement_import import commit_import
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.device_transport import _family_devices, open_families_on_the_server
from tests.quota_cases import legacy_create_unit
from tests.test_measurement_import_service import _limits, _samples, _stage
from tests.test_measurements import _auth, _ctx
from tests.test_profile_sync_permissions import mirror_case, track_opens

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.asyncio]
operation = ContextVar("mirror_pg_operation", default=None)


@dataclass(frozen=True)
class MirrorRaceResult:
    blocking_edge_observed: bool
    mirrors_committed: int
    destination_unwraps: int
    primary_readings_committed: int
    current_destination_role: Role


async def _manager(client, family_id, actor_id):
    token, _, _ = await _ctx(client, f"mirror-manager-{uuid.uuid4().hex}@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=uid, family_id=family_id, role=Role.owner))
        (
            await session.scalar(
                select(Membership).where(
                    Membership.family_id == family_id, Membership.user_id == actor_id
                )
            )
        ).role = Role.member
        await session.commit()
    return uid


def _lock_gates(pg_race, monkeypatch, *, winner, write_families, target):
    gate = pg_race.checkpoint("winner-owns-family")
    gate.start.set()
    pids, arrived, traces = {}, {"write": asyncio.Event(), "change": asyncio.Event()}, []
    originals = (retention.acquire_family_crypto_lock, deps.acquire_family_crypto_lock)

    def wrap(original):
        async def locked(session, family_id, **kwargs):
            name = operation.get()
            if name in arrived:
                pids[name] = await session.scalar(text("SELECT pg_backend_pid()"))
                arrived[name].set()
            held = family_id in session.info.get("family_crypto_locks", {})
            result = await original(session, family_id, **kwargs)
            if not held:
                traces.append((name, family_id))
            if name == winner and family_id == (max(write_families) if name == "write" else target):
                if not gate.arrived.is_set():
                    await gate.pause()
            return result

        return locked

    monkeypatch.setattr(retention, "acquire_family_crypto_lock", wrap(originals[0]))
    monkeypatch.setattr(deps, "acquire_family_crypto_lock", wrap(originals[1]))
    return gate, pids, arrived, traces


async def _locked_admin(family_id, current, session):
    # Direct calls do not resolve Depends: reproduce the HTTP dependency chain.
    await deps.require_locked_family_access(family_id, current, session)
    return await deps.require_locked_family_admin(family_id, current, session)


async def _run_blocked(pg_race, gate, pids, arrived, *, winner, write, change):
    async def invoke(name):
        token = operation.set(name)
        try:
            return await (write() if name == "write" else change())
        finally:
            operation.reset(token)

    loser = "change" if winner == "write" else "write"

    async def first():
        return await invoke(winner)

    async def second():
        await gate.arrived.wait()
        task = asyncio.create_task(invoke(loser))
        try:
            await arrived[loser].wait()
            await pg_race.assert_blocked(pids[loser], pids[winner])
            # Third backend sees neither participant's uncommitted mutations.
            async with pg_race.observer() as observer:
                assert await observer.scalar(text("SELECT pg_backend_pid()")) not in pids.values()
            gate.release.set()
            return await task
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return await pg_race.run(first, second)


async def run_mirror_demotion_race(pg_race, pg_client, monkeypatch, *, authority_change_first):
    token, fid, mid, dst, uid = await mirror_case(pg_client)
    manager = await _manager(pg_client, dst, uid)
    opened = track_opens(monkeypatch)
    winner = "change" if authority_change_first else "write"
    gate, pids, arrived, _ = _lock_gates(
        pg_race, monkeypatch, winner=winner, write_families={fid, dst}, target=dst
    )

    async def write():
        result = await pg_client.post(
            f"/families/{fid}/measurements",
            headers=_auth(token),
            json={
                "member_id": str(mid),
                "metric_type": "heart_rate",
                "unit": "bpm",
                "value": 61,
                "measured_at": "2026-10-25T01:30:00Z",
            },
        )
        assert result.status_code == 201, result.text

    async def change():
        async with pg_race.participant("demotion") as participant:
            session = participant.session
            current = CurrentUser(await session.get(User, manager), Principal.user(str(manager)))
            await _locked_admin(dst, current, session)
            await units.update_membership(
                dst, uid, MembershipUpdate(role=Role.viewer), current, session
            )

    await _run_blocked(pg_race, gate, pids, arrived, winner=winner, write=write, change=change)
    async with pg_race.observer() as observer:

        def count(family):
            return (
                select(func.count()).select_from(Measurement).where(Measurement.family_id == family)
            )

        return MirrorRaceResult(
            True,
            await observer.scalar(count(dst)),
            opened.count(dst),
            await observer.scalar(count(fid)),
            await observer.scalar(
                select(Membership.role).where(
                    Membership.family_id == dst, Membership.user_id == uid
                )
            ),
        )


@pytest.mark.parametrize("authority_change_first", [False, True])
async def test_demotion_serializes_with_mirror(
    pg_race, pg_client, monkeypatch, frozen_app_clock, authority_change_first
):
    result = await run_mirror_demotion_race(
        pg_race, pg_client, monkeypatch, authority_change_first=authority_change_first
    )
    assert result.blocking_edge_observed
    assert result.mirrors_committed == (0 if authority_change_first else 1)
    # The copy is sealed to the destination without its keys, which this request does not carry.
    assert result.destination_unwraps == 0
    assert result.primary_readings_committed == 1
    assert result.current_destination_role == Role.viewer


@pytest.mark.parametrize("authority_change_first", [False, True])
@pytest.mark.parametrize("bulk", [False, True])
async def test_delete_serializes_with_destination_demotion(
    pg_race, pg_client, monkeypatch, frozen_app_clock, authority_change_first, bulk
):
    token, fid, mid, dst, uid = await mirror_case(pg_client)
    created = await pg_client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={"member_id": str(mid), "metric_type": "heart_rate", "unit": "bpm", "value": 61},
    )
    assert created.status_code == 201, created.text
    manager = await _manager(pg_client, dst, uid)
    opened = track_opens(monkeypatch)
    winner = "change" if authority_change_first else "write"
    gate, pids, arrived, trace = _lock_gates(
        pg_race, monkeypatch, winner=winner, write_families={fid, dst}, target=dst
    )

    async def write():
        path = "measurements" if bulk else f"measurements/{created.json()['id']}"
        response = await pg_client.delete(
            f"/families/{fid}/{path}",
            headers=_auth(token),
            params={"member_id": str(mid), "source": "manual"} if bulk else {},
        )
        assert response.status_code in ((404, 409) if authority_change_first else (204,)), (
            response.text
        )

    async def change():
        async with pg_race.participant("demote-delete") as participant:
            session = participant.session
            current = CurrentUser(await session.get(User, manager), Principal.user(str(manager)))
            await _locked_admin(dst, current, session)
            await units.update_membership(
                dst, uid, MembershipUpdate(role=Role.viewer), current, session
            )

    await _run_blocked(pg_race, gate, pids, arrived, winner=winner, write=write, change=change)
    families = [family for name, family in trace if name == "write"]
    assert families[:2] == sorted({fid, dst})
    if authority_change_first:
        assert opened == []
    async with pg_race.observer() as observer:
        for family in (fid, dst):
            assert await observer.scalar(
                select(func.count())
                .select_from(Measurement)
                .where(
                    Measurement.family_id == family,
                )
            ) == (1 if authority_change_first else 0)
        assert (
            await observer.scalar(
                select(Membership.role).where(
                    Membership.family_id == dst,
                    Membership.user_id == uid,
                )
            )
            == Role.viewer
        )


@pytest.mark.parametrize("authority_change_first", [False, True])
async def test_disconnect_serializes_with_admin_demotion(
    pg_race, pg_client, monkeypatch, frozen_app_clock, authority_change_first
):
    token, fid, mid, dst, uid = await mirror_case(pg_client)
    manager = await _manager(pg_client, fid, uid)
    async with db.SessionLocal() as session:
        actor = await session.scalar(
            select(Membership).where(
                Membership.family_id == fid,
                Membership.user_id == uid,
            )
        )
        actor.role = Role.admin
        row = Integration(
            family_id=fid,
            member_id=mid,
            provider="oura",
            status="active",
            connected_by_user_id=uid,
            credentials_ciphertext=b"preserved",
        )
        session.add(row)
        await session.commit()
        iid = row.id
    winner = "change" if authority_change_first else "write"
    gate, pids, arrived, _ = _lock_gates(
        pg_race, monkeypatch, winner=winner, write_families={fid, dst}, target=fid
    )

    # Both requests pass their entry authority check before the demotion commits.
    async def write():
        response = await pg_client.delete(
            f"/families/{fid}/integrations/{iid}", headers=_auth(token)
        )
        assert response.status_code in ((404, 409) if authority_change_first else (204,)), (
            response.text
        )

    async def change():
        async with pg_race.participant("demote-connector") as participant:
            session = participant.session
            current = CurrentUser(await session.get(User, manager), Principal.user(str(manager)))
            await _locked_admin(fid, current, session)
            await units.update_membership(
                fid, uid, MembershipUpdate(role=Role.member), current, session
            )

    await _run_blocked(pg_race, gate, pids, arrived, winner=winner, write=write, change=change)
    async with pg_race.observer() as observer:
        row = await observer.get(Integration, iid)
        assert (row is not None) == authority_change_first
        if row is not None:
            assert row.credentials_ciphertext == b"preserved"


@pytest.mark.parametrize("authority_change_first", [False, True])
@pytest.mark.parametrize("entry", ["http", "service"])
@pytest.mark.parametrize("source_demotion", [False, True])
async def test_import_commit_serializes_with_demotion(
    pg_race,
    pg_client,
    monkeypatch,
    frozen_app_clock,
    authority_change_first,
    entry,
    source_demotion,
):
    token, fid, mid, dst, uid = await mirror_case(pg_client)
    target = fid if source_demotion else dst
    manager = await _manager(pg_client, target, uid)
    async with db.SessionLocal() as session:
        staged = await _stage(
            session,
            fid,
            mid,
            uid,
            _samples(1, start=frozen_app_clock - datetime.timedelta(days=1)),
            [],
            _limits(),
            frozen_app_clock,
        )
        await session.commit()
        original = await session.scalar(
            select(ImportRun.staged_ciphertext).where(ImportRun.id == staged.run_id)
        )
    opened = track_opens(monkeypatch)
    winner = "change" if authority_change_first else "write"
    gate, pids, arrived, trace = _lock_gates(
        pg_race, monkeypatch, winner=winner, write_families={fid, dst}, target=target
    )
    run_locks = []

    def sql(state):
        if (
            operation.get() == "write"
            and getattr(state.statement, "_for_update_arg", None) is not None
            and "import_runs" in str(state.statement)
        ):
            run_locks.append(len(trace))

    event.listen(Session, "do_orm_execute", sql)

    async def write():
        expected = (404, 409) if source_demotion and authority_change_first else (200,)
        if entry == "http":
            result = await pg_client.post(
                f"/families/{fid}/measurements/import/{staged.run_id}/commit", headers=_auth(token)
            )
            assert result.status_code in expected, result.text
        else:
            async with pg_race.participant("import") as participant:
                try:
                    result = await commit_import(
                        participant.session,
                        family_id=fid,
                        run_id=staged.run_id,
                        principal=Principal.user(str(uid)),
                        acting_user_id=uid,
                        now=frozen_app_clock,
                    )
                    assert 200 in expected and result.created == 1
                    await participant.session.commit()
                except HTTPException as exc:
                    assert exc.status_code in expected

    async def change():
        async with pg_race.participant("demotion") as participant:
            current = CurrentUser(
                await participant.session.get(User, manager), Principal.user(str(manager))
            )
            await _locked_admin(target, current, participant.session)
            await units.update_membership(
                target, uid, MembershipUpdate(role=Role.viewer), current, participant.session
            )

    try:
        await _run_blocked(pg_race, gate, pids, arrived, winner=winner, write=write, change=change)
    finally:
        event.remove(Session, "do_orm_execute", sql)
    async with pg_race.observer() as observer:
        refused = source_demotion and authority_change_first
        run = await observer.get(ImportRun, staged.run_id)
        assert run.status == ("pending" if refused else "completed")
        for family, expected in (
            (fid, 0 if refused else 1),
            (dst, 0 if authority_change_first else 1),
        ):
            assert (
                await observer.scalar(
                    select(func.count())
                    .select_from(Measurement)
                    .where(Measurement.family_id == family)
                )
                == expected
            )
        if refused:
            assert (
                await observer.scalar(
                    select(ImportRun.staged_ciphertext).where(ImportRun.id == staged.run_id)
                )
                == original
            )
            assert opened == [] and run_locks == []
        else:
            first_run = run_locks[0]
            assert [family for name, family in trace[:first_run] if name == "write"] == sorted(
                (fid, dst)
            )
            if authority_change_first:
                assert dst not in opened
        assert (
            await observer.scalar(
                select(Membership.role).where(
                    Membership.family_id == target, Membership.user_id == uid
                )
            )
            == Role.viewer
        )


@pytest.mark.parametrize("authority_change_first", [False, True])
async def test_departure_serializes_with_backfill(
    pg_race, pg_client, monkeypatch, frozen_app_clock, authority_change_first
):
    token, fid, mid, dst, uid = await mirror_case(pg_client, Role.viewer)
    result = await pg_client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={
            "member_id": str(mid),
            "metric_type": "heart_rate",
            "unit": "bpm",
            "value": 61,
            "measured_at": "2026-10-25T01:30:00Z",
        },
    )
    assert result.status_code == 201
    manager = await _manager(pg_client, fid, uid)
    async with db.SessionLocal() as session:
        (
            await session.scalar(
                select(Membership).where(Membership.family_id == dst, Membership.user_id == uid)
            )
        ).role = Role.member
        await session.commit()
    opened = track_opens(monkeypatch)
    winner = "change" if authority_change_first else "write"
    gate, pids, arrived, _ = _lock_gates(
        pg_race, monkeypatch, winner=winner, write_families={fid, dst}, target=fid
    )

    async def write():
        response = await pg_client.post(f"/families/{fid}/profile-sync", headers=_auth(token))
        if authority_change_first:
            assert response.status_code == 404
        else:
            assert response.status_code == 200, response.text
            assert response.json()["mirrored"] == 1

    async def change():
        async with pg_race.participant("departure") as participant:
            current = CurrentUser(
                await participant.session.get(User, manager), Principal.user(str(manager))
            )
            await _locked_admin(fid, current, participant.session)
            await units.remove_membership(fid, uid, current, participant.session)

    await _run_blocked(pg_race, gate, pids, arrived, winner=winner, write=write, change=change)
    if authority_change_first:
        assert fid not in opened
    async with pg_race.observer() as observer:
        assert await observer.scalar(
            select(func.count()).select_from(Measurement).where(Measurement.family_id == dst)
        ) == (0 if authority_change_first else 1)
        assert (
            await observer.scalar(
                select(Membership.id).where(Membership.family_id == fid, Membership.user_id == uid)
            )
            is None
        )


@pytest.mark.parametrize("authority_change_first", [False, True])
@pytest.mark.parametrize("third_destination", [False, True])
@pytest.mark.parametrize("entry", ["batch", "import"])
async def test_reciprocal_import_commits_freeze_complete_family_set(
    pg_race,
    pg_client,
    monkeypatch,
    frozen_app_clock,
    authority_change_first,
    third_destination,
    entry,
):
    token, fid, mid, dst, uid = await mirror_case(pg_client)
    open_families_on_the_server(monkeypatch.setattr)  # the import service is called directly
    async with db.SessionLocal() as session:
        dest_member = await session.scalar(
            select(FamilyMember.id).where(
                FamilyMember.family_id == dst, FamilyMember.user_id == uid
            )
        )
    families = {fid, dst}
    if third_destination:
        # UUIDs are random: create until C sorts first, proving a late appended lock is unsafe.
        # A fixed UUID for the family itself is not required; reorder A/B/C labels instead.
        response = await legacy_create_unit(
            pg_client,
            "/units",
            headers=_auth(token),
            json={"name": "Third", "password": "correct horse battery staple"},
        )
        assert response.status_code == 201
        third = response.json()["id"]
        families.add(uuid.UUID(third))
        # The device holds the new family's keys from the first request that names it.
        listed = await pg_client.get(f"/families/{third}/members", headers=_auth(token))
        assert listed.status_code == 200, listed.text
        ordered = sorted(families)
        # Choose the two largest families as the two writing endpoints.
        fid, dst = ordered[1:]
        async with db.SessionLocal() as session:
            mid = await session.scalar(
                select(FamilyMember.id).where(
                    FamilyMember.family_id == fid, FamilyMember.user_id == uid
                )
            )
            dest_member = await session.scalar(
                select(FamilyMember.id).where(
                    FamilyMember.family_id == dst, FamilyMember.user_id == uid
                )
            )
    endpoints = [(fid, mid), (dst, dest_member)]
    if authority_change_first:
        endpoints.reverse()
    runs = []
    for i, (family, member) in enumerate(endpoints):
        async with db.SessionLocal() as session:
            stage = await _stage(
                session,
                family,
                member,
                uid,
                _samples(1, start=frozen_app_clock - datetime.timedelta(days=1, minutes=i)),
                [],
                _limits(),
                frozen_app_clock,
            )
            await session.commit()
            runs.append(stage.run_id)
    gate, pids, arrived, trace = _lock_gates(
        pg_race, monkeypatch, winner="write", write_families=families, target=next(iter(families))
    )

    async def commit(index):
        family, member = endpoints[index]
        if entry == "import":
            async with pg_race.participant(f"import-{index}") as participant:
                result = await commit_import(
                    participant.session,
                    family_id=family,
                    run_id=runs[index],
                    principal=Principal.user(str(uid)),
                    acting_user_id=uid,
                    now=frozen_app_clock,
                )
                assert result.created == 1
                await participant.session.commit()
        else:
            response = await pg_client.post(
                f"/families/{family}/measurements/batch",
                headers=_auth(token),
                json={
                    "measurements": [
                        {
                            "member_id": str(member),
                            "metric_type": "heart_rate",
                            "unit": "bpm",
                            "value": 61,
                            "measured_at": (
                                frozen_app_clock - datetime.timedelta(days=1, minutes=index)
                            ).isoformat(),
                        }
                    ]
                },
            )
            assert response.status_code == 201, response.text

    run_locks = []

    def track_run_lock(state):
        statement = state.statement
        if getattr(statement, "_for_update_arg", None) is not None and "import_runs" in str(
            statement
        ):
            run_locks.append((operation.get(), len(trace)))

    event.listen(Session, "do_orm_execute", track_run_lock)
    try:
        await _run_blocked(
            pg_race,
            gate,
            pids,
            arrived,
            winner="write",
            write=lambda: commit(0),
            change=lambda: commit(1),
        )
    finally:
        event.remove(Session, "do_orm_execute", track_run_lock)
    for name in ("write", "change"):
        assert [f for op, f in trace if op == name][: len(families)] == sorted(families)
        if entry == "import":
            positions = [index for op, index in run_locks if op == name]
            assert len(positions) == 1
            assert [f for op, f in trace[: positions[0]] if op == name] == sorted(families)
    async with pg_race.observer() as observer:
        readings = list(
            await observer.scalars(select(Measurement).where(Measurement.family_id.in_(families)))
        )
        assert sum(m.origin_id is None for m in readings) == 2
        assert sum(m.origin_id is not None for m in readings) == 2 * (len(families) - 1)
        if entry == "import":
            assert all([(await observer.get(ImportRun, r)).status == "completed" for r in runs])


async def test_import_commit_rechecks_grown_destination_set(
    pg_race, pg_client, monkeypatch, frozen_app_clock
):
    token, fid, mid, dst, uid = await mirror_case(pg_client)
    async with db.SessionLocal() as session:
        staged = await _stage(
            session,
            fid,
            mid,
            uid,
            _samples(1, start=frozen_app_clock - datetime.timedelta(days=1)),
            [],
            _limits(),
            frozen_app_clock,
        )
        await session.commit()
    gate = pg_race.checkpoint("discovery-before-families")
    gate.start.set()
    original = retention._user_family_ids
    first = True

    async def discovered(session, user_id):
        nonlocal first
        result = await original(session, user_id)
        if operation.get() == "write" and first:
            first = False
            await gate.pause()
        return result

    monkeypatch.setattr(retention, "_user_family_ids", discovered)
    created = []

    async def writer():
        token_ctx = operation.set("write")
        try:
            async with pg_race.participant("import") as participant:
                result = await commit_import(
                    participant.session,
                    family_id=fid,
                    run_id=staged.run_id,
                    principal=Principal.user(str(uid)),
                    acting_user_id=uid,
                    now=frozen_app_clock,
                )
                assert result.created == 1 and result.mirrored == 2
                await participant.session.commit()
        finally:
            operation.reset(token_ctx)

    async def join():
        await gate.arrived.wait()
        response = await legacy_create_unit(
            pg_client,
            "/units",
            json={"name": "Joined during discovery", "password": "correct horse battery staple"},
            headers=_auth(token),
        )
        assert response.status_code == 201, response.text
        created.append(uuid.UUID(response.json()["id"]))
        gate.release.set()

    await pg_race.run(writer, join)
    async with pg_race.observer() as observer:
        for family in (fid, dst, *created):
            assert (
                await observer.scalar(
                    select(func.count())
                    .select_from(Measurement)
                    .where(Measurement.family_id == family)
                )
                == 1
            )
        assert (await observer.get(ImportRun, staged.run_id)).status == "completed"


@pytest.mark.parametrize("authority_change_first", [False, True])
@pytest.mark.parametrize("correction", [False, True])
async def test_connector_persistence_serializes_with_revoke_or_readonly_correction(
    pg_race, pg_client, monkeypatch, frozen_app_clock, authority_change_first, correction
):
    from app.api.integrations import remove_integration
    from app.services.connector_ingest import persist_pulled_samples
    from tests.test_connector_ingest import sample
    from tests.test_oauth_sync import _make_integration

    token, fid, mid, dst, uid = await mirror_case(pg_client)
    manager = await _manager(pg_client, dst if correction else fid, uid)
    iid = await _make_integration(
        str(fid), str(mid), {"access_token": "AT"}, connected_by_user_id=uid
    )
    at = frozen_app_clock - datetime.timedelta(days=1)
    if correction:
        open_families_on_the_server(monkeypatch.setattr)  # the copy's family; one request holds one
        async with db.SessionLocal() as session:
            assert (
                await persist_pulled_samples(
                    session,
                    integration=await session.get(Integration, iid),
                    principal=Principal.worker("integrations"),
                    provider="oura",
                    samples=[sample(at, 60)],
                )
            ).created == 1
            await session.commit()
    opened = track_opens(monkeypatch)
    winner = "change" if authority_change_first else "write"
    gate, pids, arrived, _ = _lock_gates(
        pg_race,
        monkeypatch,
        winner=winner,
        write_families={fid, dst},
        target=dst if correction else fid,
    )

    async def write():
        async with pg_race.participant("connector") as participant:
            row = await participant.session.get(Integration, iid)
            # The delete-first case can load no row; a queued sync likewise returns zero.
            if row is None:
                return
            # Only a pull with the family's keys ("Sync now") replaces a stored reading.
            keys = _family_devices[fid].bundle(fid)
            with with_vault_bundle(keys) if correction else contextlib.nullcontext():
                counts = await persist_pulled_samples(
                    participant.session,
                    integration=row,
                    principal=Principal.worker("integrations"),
                    provider="oura",
                    samples=[sample(at, 65)],
                )
            if authority_change_first:
                assert counts.created == counts.updated == 0
            else:
                assert counts.updated == 1 if correction else counts.created == 1
            await participant.session.commit()

    async def change():
        async with pg_race.participant("revoke") as participant:
            session = participant.session
            current = CurrentUser(await session.get(User, manager), Principal.user(str(manager)))
            if correction:
                await _locked_admin(dst, current, session)
                await units.update_membership(
                    dst, uid, MembershipUpdate(role=Role.viewer), current, session
                )
            else:
                await remove_integration(fid, iid, current, session)

    await _run_blocked(pg_race, gate, pids, arrived, winner=winner, write=write, change=change)
    if authority_change_first:
        assert dst not in opened
    async with pg_race.observer() as observer:
        for family in (fid, dst):
            assert await observer.scalar(
                select(func.count()).select_from(Measurement).where(Measurement.family_id == family)
            ) == (1 if correction or not authority_change_first else 0)
        if not correction:
            assert await observer.get(Integration, iid) is None


@pytest.mark.parametrize("authority_change_first", [False, True])
async def test_reconnect_serializes_with_connector_persist(
    pg_race, pg_client, monkeypatch, frozen_app_clock, authority_change_first
):
    from unittest.mock import AsyncMock

    from app.api import integrations as integration_api
    from app.services import oauth_health as oauth
    from tests.test_connector_ingest import sample
    from tests.test_oauth_sync import _make_integration

    token, fid, mid, dst, uid = await mirror_case(pg_client)
    manager = await _manager(pg_client, fid, uid)
    iid = await _make_integration(
        str(fid), str(mid), {"access_token": "OLD"}, connected_by_user_id=uid
    )
    io = pg_race.checkpoint("provider-return")
    io.start.set()
    won = pg_race.checkpoint("winner-persist-lock")
    won.start.set()
    lock = retention.acquire_family_crypto_lock
    pids = {}
    waiting = {"write": asyncio.Event(), "change": asyncio.Event()}
    winner = "change" if authority_change_first else "write"
    post_io = False

    async def tracked(session, family_id, **kwargs):
        name = operation.get()
        if name == "change" or (name == "write" and post_io):
            pids[name] = await session.scalar(text("SELECT pg_backend_pid()"))
            waiting[name].set()
        result = await lock(session, family_id, **kwargs)
        if (
            name == winner
            and (name == "change" or post_io)
            and family_id == (fid if name == "change" else max(fid, dst))
            and not won.arrived.is_set()
        ):
            await won.pause()
        return result

    monkeypatch.setattr(retention, "acquire_family_crypto_lock", tracked)
    monkeypatch.setattr(oauth, "is_enabled", lambda provider: provider == "oura")
    monkeypatch.setattr(integration_api, "integration_enabled_for", AsyncMock(return_value=True))
    monkeypatch.setattr(oauth, "exchange_code", AsyncMock(return_value={"access_token": "NEW"}))
    monkeypatch.setattr(
        oauth, "ensure_fresh", AsyncMock(side_effect=lambda client, provider, bundle: bundle)
    )

    async def fetch(client, provider, access, since, until, **kwargs):
        nonlocal post_io
        if access == "OLD":
            await io.pause()
            post_io = True
            return oauth.FetchResult(
                [sample(frozen_app_clock - datetime.timedelta(days=1), 61)], []
            )
        return oauth.FetchResult([], [])

    monkeypatch.setattr(oauth, "fetch_readings", fetch)

    async def write():
        op = operation.set("write")
        try:
            async with pg_race.participant("old-pull") as participant:
                row = await participant.session.get(Integration, iid)
                changed = await oauth.sync_oauth_integration(
                    participant.session, row, Principal.worker("integrations")
                )
                assert changed == (0 if authority_change_first else 1)
                await participant.session.commit()
        finally:
            operation.reset(op)

    async def change():
        op = operation.set("change")
        try:
            async with pg_race.participant("reconnect") as participant:
                current = CurrentUser(
                    await participant.session.get(User, manager), Principal.user(str(manager))
                )
                from app.schemas import OAuthComplete

                request = OAuthComplete(
                    code="new-code", state=oauth.sign_state("oura", fid, mid), member_id=mid
                )
                await integration_api.oauth_complete(
                    fid, "oura", request, current, participant.session, None
                )
        finally:
            operation.reset(op)

    async def orchestrate():
        await io.arrived.wait()
        # Initial credential phase has committed: no family lock spans provider I/O.
        async with pg_race.observer() as observer:
            from app.security.locks import acquire_family_crypto_lock

            for family in sorted((fid, dst)):
                assert await acquire_family_crypto_lock(observer, family)
        task = None
        try:
            if authority_change_first:
                task = asyncio.create_task(change())
                await won.arrived.wait()
                io.release.set()
                await waiting["write"].wait()
                await pg_race.assert_blocked(pids["write"], pids["change"])
            else:
                io.release.set()
                await won.arrived.wait()
                task = asyncio.create_task(change())
                await waiting["change"].wait()
                await pg_race.assert_blocked(pids["change"], pids["write"])
            won.release.set()
            await task
        finally:
            io.release.set()
            won.release.set()
            if task is not None:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    await pg_race.run(write, orchestrate)
    async with pg_race.observer() as observer:
        row = await observer.get(Integration, iid)
        assert row.connected_by_user_id == manager
        bundle = await oauth._load_bundle(observer, row, Principal.worker("test"))
        assert bundle["access_token"] == "NEW"
        for family in (fid, dst):
            assert await observer.scalar(
                select(func.count()).select_from(Measurement).where(Measurement.family_id == family)
            ) == (0 if authority_change_first else 1)


@pytest.mark.parametrize("authority_change_first", [False, True])
async def test_one_shot_import_serializes_with_demotion(
    pg_race, pg_client, monkeypatch, frozen_app_clock, authority_change_first
):
    token, fid, mid, dst, uid = await mirror_case(pg_client)
    manager = await _manager(pg_client, dst, uid)
    opened = track_opens(monkeypatch)
    winner = "change" if authority_change_first else "write"
    gate, pids, arrived, _ = _lock_gates(
        pg_race, monkeypatch, winner=winner, write_families={fid, dst}, target=dst
    )

    async def write():
        response = await pg_client.post(
            f"/families/{fid}/measurements/import",
            headers=_auth(token),
            data={"member_id": str(mid), "fmt": "csv"},
            files={
                "file": (
                    "readings.csv",
                    b"metric,value,unit,date\nheart rate,61,bpm,2026-10-25T01:30:00Z\n",
                    "text/csv",
                )
            },
        )
        assert response.status_code == 201, response.text
        assert response.json()["created"] == 1

    async def change():
        async with pg_race.participant("demote") as participant:
            current = CurrentUser(
                await participant.session.get(User, manager), Principal.user(str(manager))
            )
            await _locked_admin(dst, current, participant.session)
            await units.update_membership(
                dst, uid, MembershipUpdate(role=Role.viewer), current, participant.session
            )

    await _run_blocked(pg_race, gate, pids, arrived, winner=winner, write=write, change=change)
    async with pg_race.observer() as observer:
        assert (
            await observer.scalar(
                select(func.count()).select_from(Measurement).where(Measurement.family_id == fid)
            )
            == 1
        )
        assert await observer.scalar(
            select(func.count()).select_from(Measurement).where(Measurement.family_id == dst)
        ) == (0 if authority_change_first else 1)
        assert (
            await observer.scalar(
                select(Membership.role).where(
                    Membership.family_id == dst, Membership.user_id == uid
                )
            )
            == Role.viewer
        )
    if authority_change_first:
        assert dst not in opened


@pytest.mark.parametrize(
    "instant",
    [
        "2026-03-29T00:30:00Z",
        "2026-03-29T01:30:00Z",
        "2026-10-25T00:30:00Z",
        "2026-10-25T01:30:00Z",
        "2026-10-18T00:15:00+05:45",
    ],
)
async def test_mirror_correction_preserves_native_timezone_instants(
    pg_race, pg_client, frozen_app_clock, instant
):
    token, fid, mid, dst, _ = await mirror_case(pg_client)
    expected = datetime.datetime.fromisoformat(instant.replace("Z", "+00:00")).astimezone(
        datetime.UTC
    )
    assert expected < frozen_app_clock
    for value in (61, 62):
        response = await pg_client.post(
            f"/families/{fid}/measurements",
            headers=_auth(token),
            json={
                "member_id": str(mid),
                "metric_type": "heart_rate",
                "unit": "bpm",
                "value": value,
                "measured_at": instant,
                "overwrite": value == 62,
            },
        )
        assert response.status_code == 201, response.text
        async with pg_race.observer() as observer:
            rows = list(
                await observer.scalars(
                    select(Measurement).where(Measurement.family_id.in_([fid, dst]))
                )
            )
            assert len(rows) == 2
            assert all(
                r.measured_at.tzinfo is not None
                and r.measured_at.astimezone(datetime.UTC) == expected
                for r in rows
            )


async def test_backfill_locks_historical_destination_before_source_open(
    pg_race, pg_client, monkeypatch, frozen_app_clock
):
    from app.security.locks import acquire_family_crypto_lock

    token, fid, mid, dst, uid = await mirror_case(pg_client)
    response = await legacy_create_unit(
        pg_client,
        "/units",
        headers=_auth(token),
        json={"name": "Historical", "password": "correct horse battery staple"},
    )
    assert response.status_code == 201, response.text
    third = uuid.UUID(response.json()["id"])
    await _manager(pg_client, third, uid)
    response = await pg_client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={
            "member_id": str(mid),
            "metric_type": "heart_rate",
            "unit": "bpm",
            "value": 61,
            "measured_at": "2026-10-25T01:30:00Z",
        },
    )
    assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        await session.delete(
            await session.scalar(
                select(Membership).where(Membership.family_id == third, Membership.user_id == uid)
            )
        )
        (
            await session.scalar(
                select(FamilyMember).where(
                    FamilyMember.family_id == third, FamilyMember.user_id == uid
                )
            )
        ).user_id = None
        await session.delete(
            await session.scalar(select(Measurement).where(Measurement.family_id == dst))
        )
        await session.commit()
    opened = track_opens(monkeypatch)
    ready = asyncio.Event()
    waiter = []
    trace = []
    lock = retention.acquire_family_crypto_lock

    async def tracked(session, family, **kwargs):
        if family == third:
            waiter.append(await session.scalar(text("SELECT pg_backend_pid()")))
            ready.set()
        result = await lock(session, family, **kwargs)
        trace.append(family)
        return result

    monkeypatch.setattr(retention, "acquire_family_crypto_lock", tracked)
    async with pg_race.participant("historical-family-busy") as holder:
        assert await acquire_family_crypto_lock(holder.session, third, blocking=True)
        task = asyncio.create_task(
            pg_client.post(f"/families/{fid}/profile-sync", headers=_auth(token))
        )
        try:
            async with asyncio.timeout(pg_race.watchdog_seconds):
                await ready.wait()
                await pg_race.assert_blocked(waiter[0], holder.pid)
                assert opened == []
                async with pg_race.observer() as observer:
                    assert (
                        await observer.scalar(
                            select(func.count())
                            .select_from(Measurement)
                            .where(Measurement.family_id == dst)
                        )
                        == 0
                    )
                await holder.session.commit()
                response = await task
                assert response.status_code == 200, response.text
                assert response.json()["mirrored"] == 1
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert trace[:3] == sorted((fid, dst, third))
    assert third not in opened and fid in opened
    async with pg_race.observer() as observer:
        for family in (fid, dst, third):
            assert (
                await observer.scalar(
                    select(func.count())
                    .select_from(Measurement)
                    .where(Measurement.family_id == family)
                )
                == 1
            )


async def test_import_family_lock_timeout_keeps_pending_run(
    pg_race, pg_client, monkeypatch, frozen_app_clock
):
    from app.security.locks import acquire_family_crypto_lock

    _, fid, mid, dst, uid = await mirror_case(pg_client)
    async with db.SessionLocal() as session:
        staged = await _stage(
            session,
            fid,
            mid,
            uid,
            _samples(1, start=frozen_app_clock - datetime.timedelta(days=1)),
            [],
            _limits(),
            frozen_app_clock,
        )
        await session.commit()
        original = await session.scalar(
            select(ImportRun.staged_ciphertext).where(ImportRun.id == staged.run_id)
        )
    opened = track_opens(monkeypatch)
    waiting = asyncio.Event()
    waiter = []
    lock = retention.acquire_family_crypto_lock

    async def tracked(session, family_id, **kwargs):
        if family_id == min(fid, dst):
            waiter.append(await session.scalar(text("SELECT pg_backend_pid()")))
            waiting.set()
        return await lock(session, family_id, **kwargs)

    monkeypatch.setattr(retention, "acquire_family_crypto_lock", tracked)

    async def commit():
        async with pg_race.participant("timed-import") as participant:
            session = participant.session
            await session.execute(text("SET LOCAL lock_timeout = '1s'"))
            with pytest.raises(HTTPException) as error:
                await commit_import(
                    session,
                    family_id=fid,
                    run_id=staged.run_id,
                    principal=Principal.user(str(uid)),
                    acting_user_id=uid,
                    now=frozen_app_clock,
                )
            assert error.value.status_code == 409
            assert error.value.headers["Retry-After"] == "1"
            assert not session.in_transaction()

    async with pg_race.participant("family-lock-holder") as holder:
        assert await acquire_family_crypto_lock(holder.session, min(fid, dst), blocking=True)
        task = asyncio.create_task(commit())
        try:
            async with asyncio.timeout(pg_race.watchdog_seconds):
                await waiting.wait()
                await pg_race.assert_blocked(waiter[0], holder.pid)
                await task
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert opened == []
    async with pg_race.observer() as observer:
        run = await observer.get(ImportRun, staged.run_id)
        assert run.status == "pending"
        assert (
            await observer.scalar(
                select(ImportRun.staged_ciphertext).where(ImportRun.id == staged.run_id)
            )
            == original
        )
        assert (
            await observer.scalar(
                select(func.count())
                .select_from(Measurement)
                .where(Measurement.family_id.in_([fid, dst]))
            )
            == 0
        )
