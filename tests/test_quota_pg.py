"""Quota and person-churn admission races on a real PostgreSQL.

Two real HTTP writers race through their production service chain on independent
backends. The first holds right after its REAL admission returned (before any row or blob
write) until a third connection observes the second backend blocked on it with
``pg_blocking_pids``; then it is released (commit or rollback). The admission functions
are wrapped and delegated, never replaced. Final state is read from a fresh session.
"""

from __future__ import annotations

import asyncio
import datetime
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.main import app
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.quota import PersonCreationDaily
from app.services import exercise as exercise_service
from app.services import quota as quota_service
from tests.device_transport import provision_family_key
from tests.test_quotas_taxonomy import _auth, _ctx

pytestmark = [pytest.mark.pg_race, pytest.mark.security_foundation, pytest.mark.asyncio]


def _route(n: int) -> list[dict]:
    return [{"lat": 51.5 + i / 10_000, "lng": -0.12 + i / 10_000} for i in range(n)]


def _route_bytes(n: int) -> int:
    import json

    return len(json.dumps({"points": _route(n)}).encode())


@dataclass
class QuotaRaceResult:
    statuses: list[int] = field(default_factory=list)
    refused_codes: list[str] = field(default_factory=list)
    participant_pids: list[int] = field(default_factory=list)
    observer_pid: int = 0
    blocking_edge_observed: bool = False
    committed_usage: int = 0
    committed_people: int = 0
    daily_count: int = 0


async def _race(
    pg_race,
    pg_client,
    monkeypatch,
    *,
    calls: dict[str, object],
    first: str,
    rollback_first: bool = False,
    hold: str = "admit_quota",
) -> tuple[list, dict[str, int]]:
    """Run two labelled request coroutines; the first holds after its real admission."""
    order = [first, "b" if first == "a" else "a"]
    label_of: ContextVar[str] = ContextVar("d4_label")
    request_session: ContextVar[AsyncSession] = ContextVar("d4_session")
    pids: dict[str, int] = {}
    holding, release = asyncio.Event(), asyncio.Event()

    def wrap(real):
        async def held(*args, **kwargs):
            result = await real(*args, **kwargs)
            if label_of.get(None) == order[0] and not holding.is_set():
                holding.set()
                await release.wait()
                if rollback_first:
                    raise RuntimeError("injected failure after admission")
            return result

        return held

    if hold == "admit_quota":
        real = quota_service.admit_quota
        held = wrap(real)
        monkeypatch.setattr(quota_service, "admit_quota", held)
        monkeypatch.setattr(exercise_service, "admit_quota", held)
    else:
        import app.api.members as members_api

        real = quota_service.admit_person_creation
        monkeypatch.setattr(members_api, "admit_person_creation", wrap(real))

    async def participant_session():
        session = request_session.get()
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise

    async def post(label: str):
        if label == order[1]:
            await holding.wait()
        async with pg_race.participant(label) as participant:
            pids[label] = participant.pid
            ctx = request_session.set(participant.session)
            lab = label_of.set(label)
            try:
                return await calls[label]()  # type: ignore[operator]
            except RuntimeError:
                return None
            finally:
                label_of.reset(lab)
                request_session.reset(ctx)

    observed: dict[str, int] = {}

    async def witness():
        await holding.wait()
        while order[1] not in pids:
            await asyncio.sleep(0)
        await pg_race.assert_blocked(pids[order[1]], pids[order[0]])
        async with pg_race.observer() as s:
            from sqlalchemy import text

            observed["observer"] = await s.scalar(text("SELECT pg_backend_pid()"))
        release.set()

    original = app.dependency_overrides[get_session]
    app.dependency_overrides[get_session] = participant_session
    try:
        responses = await pg_race.run(lambda: post(order[0]), lambda: post(order[1]), witness)
    finally:
        app.dependency_overrides[get_session] = original
    observed.update({f"pid_{k}": v for k, v in pids.items()})
    return list(responses[:2]), observed


def _result(responses, observed) -> QuotaRaceResult:
    out = QuotaRaceResult()
    for response in responses:
        if response is None:
            out.statuses.append(500)
            continue
        out.statuses.append(response.status_code)
        if response.status_code >= 400:
            detail = response.json().get("detail")
            if isinstance(detail, dict):
                out.refused_codes.append(detail.get("code"))
    out.participant_pids = [observed["pid_a"], observed["pid_b"]]
    out.observer_pid = observed["observer"]
    out.blocking_edge_observed = True
    return out


async def _set(pg_race, family_id: str, **values) -> None:
    async with pg_race.observer() as s:
        await s.execute(update(Family).where(Family.id == uuid.UUID(family_id)).values(**values))
        await s.commit()


async def _usage(pg_race, family_id: str) -> int:
    async with pg_race.observer() as s:
        return await quota_service._storage_used(s, uuid.UUID(family_id))


@pytest.mark.parametrize("first", ["a", "b"])
async def test_actual_byte_edge_serializes(pg_race, pg_client, monkeypatch, first):
    """A document and a route race for a budget that fits exactly one of them."""
    token, fid, self_id = await _ctx(pg_client, f"d4-bytes-{uuid.uuid4().hex}@example.com")
    size = _route_bytes(10)
    await _set(pg_race, fid, storage_quota_bytes=size)
    doc = b"d" * size

    async def a():
        return await pg_client.post(
            f"/families/{fid}/documents",
            data={"member_id": self_id, "document_type": "other"},
            files={"file": ("a.txt", doc, "text/plain")},
            headers=_auth(token),
        )

    async def b():
        return await pg_client.post(
            f"/families/{fid}/workout-sessions",
            json={
                "member_id": self_id,
                "performed_on": "2026-10-01",
                "activity_type": "running",
                "route": _route(10),
            },
            headers=_auth(token),
        )

    responses, observed = await _race(
        pg_race, pg_client, monkeypatch, calls={"a": a, "b": b}, first=first
    )
    result = _result(responses, observed)
    assert sorted(result.statuses) == [201, 413]
    assert result.refused_codes == ["storage_limit_reached"]
    assert await _usage(pg_race, fid) == size
    assert len({*result.participant_pids, result.observer_pid}) == 3
    assert result.blocking_edge_observed


@pytest.mark.parametrize("first", ["a", "b"])
async def test_rolled_back_holder_admits_the_waiter(pg_race, pg_client, monkeypatch, first):
    token, fid, self_id = await _ctx(pg_client, f"d4-rollback-{uuid.uuid4().hex}@example.com")
    size = _route_bytes(10)
    await _set(pg_race, fid, storage_quota_bytes=size)

    def route_call():
        async def call():
            return await pg_client.post(
                f"/families/{fid}/workout-sessions",
                json={
                    "member_id": self_id,
                    "performed_on": "2026-10-01",
                    "activity_type": "running",
                    "route": _route(10),
                },
                headers=_auth(token),
            )

        return call

    responses, observed = await _race(
        pg_race,
        pg_client,
        monkeypatch,
        calls={"a": route_call(), "b": route_call()},
        first=first,
        rollback_first=True,
    )
    holder, winner = responses
    # The holder failed after admission (a 500 that rolled back everything it wrote).
    assert holder is None or holder.status_code == 500
    assert winner is not None and winner.status_code == 201, winner.text if winner else None
    assert await _usage(pg_race, fid) == size


@pytest.mark.parametrize("first", ["a", "b"])
async def test_concurrent_replacements_reread_the_committed_charge(
    pg_race, pg_client, monkeypatch, first
):
    token, fid, self_id = await _ctx(pg_client, f"d4-replace-{uuid.uuid4().hex}@example.com")
    body = {
        "member_id": self_id,
        "performed_on": "2026-10-01",
        "activity_type": "running",
        "route": _route(10),
    }
    created = await pg_client.post(
        f"/families/{fid}/workout-sessions", json=body, headers=_auth(token)
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    # Room for exactly one growth to 12 points: two concurrent growths cannot both fit.
    await _set(pg_race, fid, storage_quota_bytes=_route_bytes(12))

    def grow(n):
        async def call():
            return await pg_client.put(
                f"/families/{fid}/workout-sessions/{sid}",
                json={**body, "route": _route(n)},
                headers=_auth(token),
            )

        return call

    responses, observed = await _race(
        pg_race, pg_client, monkeypatch, calls={"a": grow(12), "b": grow(12)}, first=first
    )
    # Same size after the first commit: the second re-reads the committed old charge and
    # is an equal-size replacement, which fits.
    assert [r.status_code for r in responses] == [200, 200]
    assert await _usage(pg_race, fid) == _route_bytes(12)


async def _two_family_user(pg_race, pg_client) -> tuple[str, str, str, uuid.UUID]:
    """A trusted setup fixture: one login with two pre-existing memberships (the patient
    endpoint can no longer create the second family)."""
    token, fid, _ = await _ctx(pg_client, f"d4-churn-{uuid.uuid4().hex}@example.com")
    user_id = uuid.UUID((await pg_client.get("/me", headers=_auth(token))).json()["id"])
    second = uuid.uuid4()
    async with pg_race.observer() as s:
        s.add(Family(id=second, name="Legacy second family"))
        await s.flush()
        s.add(Membership(user_id=user_id, family_id=second, role=Role.owner))
        s.add(FamilyMember(family_id=second, display_name="Legacy self", user_id=user_id))
        await provision_family_key(s, second, recovery_holder_user_id=user_id)
        await s.commit()
    return token, fid, str(second), user_id


@pytest.mark.parametrize("first", ["a", "b"])
async def test_person_budget_is_decisive_across_families(pg_race, pg_client, monkeypatch, first):
    token, fid_a, fid_b, user_id = await _two_family_user(pg_race, pg_client)
    today = datetime.datetime.now(UTC).date()
    async with pg_race.observer() as s:
        await s.execute(
            update(PersonCreationDaily)
            .where(PersonCreationDaily.actor_user_id == user_id)
            .values(created_count=19)
        )
        await s.commit()

    def create(fid):
        async def call():
            return await pg_client.post(
                f"/families/{fid}/members", json={"display_name": "Kid"}, headers=_auth(token)
            )

        return call

    responses, observed = await _race(
        pg_race,
        pg_client,
        monkeypatch,
        calls={"a": create(fid_a), "b": create(fid_b)},
        first=first,
        hold="admit_person_creation",
    )
    statuses = sorted(r.status_code for r in responses)
    assert statuses == [201, 429], [r.text for r in responses]
    async with pg_race.observer() as s:
        row = await s.get(PersonCreationDaily, (user_id, today))
        assert row.created_count == 20
        people = await s.scalar(
            select(func.count())
            .select_from(FamilyMember)
            .where(FamilyMember.family_id.in_([uuid.UUID(fid_a), uuid.UUID(fid_b)]))
        )
        assert people == 3  # two selves + exactly one new person


@pytest.mark.parametrize("first", ["a", "b"])
async def test_absent_counter_row_upsert_serializes(pg_race, pg_client, first):
    """Both creators start from NO row: the unique-key insert conflict is the decisive wait."""
    token, _, _ = await _ctx(pg_client, f"d4-absent-{uuid.uuid4().hex}@example.com")
    user_id = uuid.UUID((await pg_client.get("/me", headers=_auth(token))).json()["id"])
    noon = datetime.datetime(2026, 10, 19, 12, tzinfo=UTC)
    order = [first, "b" if first == "a" else "a"]
    holding, release = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}
    outcome: dict[str, str] = {}

    async def creator(label: str):
        if label == order[1]:
            await holding.wait()
        async with pg_race.participant(label) as participant:
            pids[label] = participant.pid
            try:
                await quota_service.admit_person_creation(
                    participant.session, actor_user_id=user_id, incoming=11, now=noon
                )
            except Exception as exc:  # noqa: BLE001 - the refusal is the expected outcome
                outcome[label] = getattr(exc, "detail", {}).get("code", type(exc).__name__)
                return
            if label == order[0]:
                holding.set()
                await release.wait()
            await participant.session.commit()
            outcome[label] = "admitted"

    async def witness():
        await holding.wait()
        while order[1] not in pids:
            await asyncio.sleep(0)
        await pg_race.assert_blocked(pids[order[1]], pids[order[0]])
        release.set()

    await pg_race.run(lambda: creator(order[0]), lambda: creator(order[1]), witness)
    assert outcome == {order[0]: "admitted", order[1]: "person_creation_limit"}
    async with pg_race.observer() as s:
        row = await s.get(PersonCreationDaily, (user_id, noon.date()))
        assert row.created_count == 11


@pytest.mark.parametrize("first", ["a", "b"])
async def test_first_family_creation_admits_one(pg_race, pg_client, monkeypatch, first):
    """A membershipless active login racing two POST /units creates exactly one family."""
    from app.services import units as units_service

    token, fid, _ = await _ctx(pg_client, f"d4-first-{uuid.uuid4().hex}@example.com")
    user_id = uuid.UUID((await pg_client.get("/me", headers=_auth(token))).json()["id"])
    async with pg_race.observer() as s:
        await s.execute(
            Membership.__table__.delete().where(Membership.user_id == user_id)  # type: ignore[attr-defined]
        )
        await s.commit()
    order = [first, "b" if first == "a" else "a"]
    holding, release = asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}
    outcome: dict[str, str] = {}
    from app.models.user import User

    async def creator(label: str):
        if label == order[1]:
            await holding.wait()
        async with pg_race.participant(label) as participant:
            pids[label] = participant.pid
            session = participant.session
            owner = await session.get(User, user_id)
            try:
                await units_service.create_unit(
                    session,
                    owner=owner,
                    name=f"First {label}",
                    is_personal=True,
                    self_member_name="Me",
                )
            except Exception as exc:  # noqa: BLE001
                outcome[label] = getattr(exc, "detail", {}).get("code", type(exc).__name__)
                return
            if label == order[0]:
                holding.set()
                await release.wait()
            await session.commit()
            outcome[label] = "created"

    async def witness():
        await holding.wait()
        while order[1] not in pids:
            await asyncio.sleep(0)
        await pg_race.assert_blocked(pids[order[1]], pids[order[0]])
        release.set()

    await pg_race.run(lambda: creator(order[0]), lambda: creator(order[1]), witness)
    assert outcome == {order[0]: "created", order[1]: "family_already_exists"}
    async with pg_race.observer() as s:
        assert (
            await s.scalar(
                select(func.count()).select_from(Membership).where(Membership.user_id == user_id)
            )
            == 1
        )


async def test_admission_lock_serializes_admissions_but_not_fk_inserts(pg_race, pg_client):
    """The families-row admission lock is FOR NO KEY UPDATE. A second
    admission still waits (the serialization the quota relies on), but an unrelated child
    INSERT — whose FK check takes KEY SHARE on the same row — is not blocked behind it."""
    from sqlalchemy import text

    token, fid, _ = await _ctx(pg_client, f"d4-nokey-{uuid.uuid4().hex}@example.com")
    family_id = uuid.UUID(fid)
    async with pg_race.participant("holder") as holder:
        await quota_service.admit_quota(holder.session, family_id, members=1)
        async with pg_race.participant("child") as child:
            await child.session.execute(text("SET LOCAL lock_timeout = '2s'"))
            child.session.add(FamilyMember(family_id=family_id, display_name="FK child"))
            await child.session.flush()  # would time out under FOR UPDATE
            await child.session.rollback()
        held = asyncio.Event()

        async def second_admission():
            async with pg_race.participant("waiter") as waiter:
                held.set()
                await quota_service.admit_quota(waiter.session, family_id, members=1)
                return waiter.pid

        task = asyncio.create_task(second_admission())
        await held.wait()
        async with pg_race.observer() as s:
            for _ in range(200):
                blocked = await s.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
                    )
                )
                if blocked:
                    break
                await asyncio.sleep(0.01)
        assert blocked, "a second admission must wait for the first"
        await holder.session.rollback()
        await asyncio.wait_for(task, 10)
