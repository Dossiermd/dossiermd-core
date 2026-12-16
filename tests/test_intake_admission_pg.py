"""Intake admission races on a real PostgreSQL (two backends, observed blocking).

Each scenario sends two real public submissions through the HTTP service chain. The first
contender is held inside admission (after it charged the use, before commit) until the
observer sees the second backend blocked on it via ``pg_blocking_pids``; only then is it
released. The seams are wrapped and delegated, never replaced.
"""

from __future__ import annotations

import asyncio
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.main import app
from app.models.audit import AuditAction, AuditLog
from app.models.intake import IntakeLink, IntakeSubmission
from app.services import intake as intake_service
from tests.capability_client import handle_headers, intake_submit
from tests.intake_admission_cases import seed_submissions
from tests.test_intake import _ctx, _mint_link, _rich_answers, _token_from_url

pytestmark = [pytest.mark.pg_race, pytest.mark.asyncio]

_SUBMIT = "/capabilities/intake/submit"  # The former token URL answers a fixed 410


async def _handle(client, link: dict) -> dict[str, str]:
    """An intake handle opened BEFORE the race (outside the participant sessions)."""
    opened = await handle_headers(client, "intake", _token_from_url(link["url"]))
    assert isinstance(opened, dict), opened.text
    return opened


@dataclass
class IntakeRaceEvidence:
    statuses: list[int]
    committed_submissions: int = 0
    initial_use_sum: int = 0
    final_use_sum: int = 0
    final_pending: int = 0
    blocking_edges: list[tuple[int, int]] = field(default_factory=list)
    storage_failure_seen: bool = False
    failed_link_unchanged: bool = False
    success_audits: int = 0
    other_family_succeeded: bool = False


async def _use_sum(session: AsyncSession, family: uuid.UUID) -> int:
    return int(
        await session.scalar(
            select(func.coalesce(func.sum(IntakeLink.use_count), 0)).where(
                IntakeLink.family_id == family
            )
        )
    )


async def run_intake_race(pg_race, pg_client, monkeypatch, *, scenario: str, first: str):
    token, family_s, member = await _ctx(pg_client, f"d3-race-{uuid.uuid4().hex}@example.com")
    family = uuid.UUID(family_s)
    a = await _mint_link(pg_client, token, family_s, member, password_protect=False)
    b = (
        a
        if scenario == "last_use"
        else await _mint_link(pg_client, token, family_s, member, password_protect=False)
    )
    factory = pg_race.observer
    if scenario == "last_use":
        async with factory() as session:
            await session.execute(
                update(IntakeLink).where(IntakeLink.id == uuid.UUID(a["id"])).values(use_count=9)
            )
            await session.commit()
    seeded = 0 if scenario == "last_use" else 99 if scenario == "pending_cap" else 98
    if seeded:
        from sqlalchemy.ext.asyncio import async_sessionmaker

        seed = async_sessionmaker(pg_race.engine, expire_on_commit=False)
        await seed_submissions(family, member, seeded, session_factory=seed)
    async with factory() as session:
        initial = await _use_sum(session, family)
    links = {"a": a, "b": b}
    handles = {label: await _handle(pg_client, link) for label, link in links.items()}
    order = [first, "b" if first == "a" else "a"]
    label_of: ContextVar[str] = ContextVar("d3_race_label")
    request_session: ContextVar[AsyncSession] = ContextVar("d3_race_session")
    pids: dict[str, int] = {}
    holding, release = asyncio.Event(), asyncio.Event()
    evidence = IntakeRaceEvidence(statuses=[])
    real_store = intake_service._store_submission

    async def held_store(*args, **kwargs):
        sub = await real_store(*args, **kwargs)  # the use is charged and the row flushed
        if label_of.get() == order[0]:
            holding.set()
            await release.wait()
            if scenario == "storage_rollback":
                evidence.storage_failure_seen = True
                raise RuntimeError("injected storage failure after the charge")
        return sub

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
                return await pg_client.post(_SUBMIT, json=_rich_answers(), headers=handles[label])
            finally:
                label_of.reset(lab)
                request_session.reset(ctx)

    async def witness():
        await holding.wait()
        while order[1] not in pids:
            await asyncio.sleep(0)
        await pg_race.assert_blocked(pids[order[1]], pids[order[0]])
        evidence.blocking_edges.append((pids[order[1]], pids[order[0]]))
        release.set()

    monkeypatch.setattr(intake_service, "_store_submission", held_store)
    original = app.dependency_overrides[get_session]
    app.dependency_overrides[get_session] = participant_session
    try:
        responses = await pg_race.run(lambda: post(order[0]), lambda: post(order[1]), witness)
    finally:
        app.dependency_overrides[get_session] = original
        monkeypatch.setattr(intake_service, "_store_submission", real_store)
    evidence.statuses = sorted(r.status_code for r in responses[:2])
    async with factory() as session:
        evidence.initial_use_sum = initial
        evidence.final_use_sum = await _use_sum(session, family)
        evidence.final_pending = int(
            await session.scalar(
                select(func.count())
                .select_from(IntakeSubmission)
                .where(IntakeSubmission.family_id == family, IntakeSubmission.status == "pending")
            )
        )
        evidence.committed_submissions = (
            int(
                await session.scalar(
                    select(func.count())
                    .select_from(IntakeSubmission)
                    .where(IntakeSubmission.family_id == family)
                )
            )
            - seeded
        )
        evidence.success_audits = int(
            await session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.family_id == family,
                    AuditLog.action == AuditAction.intake_link_submit,
                )
            )
        )
        failed = await session.get(IntakeLink, uuid.UUID(links[order[0]]["id"]))
        evidence.failed_link_unchanged = failed.use_count == 0 and failed.last_used_at is None
    other_token, other_family, other_member = await _ctx(
        pg_client, f"d3-race-other-{uuid.uuid4().hex}@example.com"
    )
    other = await _mint_link(
        pg_client, other_token, other_family, other_member, password_protect=False
    )
    other_response = await intake_submit(pg_client, _token_from_url(other["url"]), _rich_answers())
    evidence.other_family_succeeded = other_response.status_code == 200
    return evidence


@pytest.mark.parametrize("first", ["a", "b"])
@pytest.mark.parametrize("scenario", ["last_use", "pending_cap"])
async def test_intake_admission_serializes(pg_race, pg_client, monkeypatch, scenario, first):
    proof = await run_intake_race(pg_race, pg_client, monkeypatch, scenario=scenario, first=first)
    assert proof.statuses == ([200, 404] if scenario == "last_use" else [200, 409])
    assert proof.committed_submissions == proof.success_audits == 1
    assert proof.final_use_sum == proof.initial_use_sum + 1
    assert proof.final_pending == (100 if scenario == "pending_cap" else 1)
    assert proof.blocking_edges
    assert proof.other_family_succeeded


@pytest.mark.parametrize("first", ["a", "b"])
async def test_intake_storage_failure_rolls_back_use(pg_race, pg_client, monkeypatch, first):
    proof = await run_intake_race(
        pg_race, pg_client, monkeypatch, scenario="storage_rollback", first=first
    )
    assert proof.statuses == [200, 500]
    assert proof.storage_failure_seen
    assert proof.failed_link_unchanged
    assert proof.final_pending == 99
    assert proof.committed_submissions == proof.success_audits == 1
    assert proof.final_use_sum == proof.initial_use_sum + 1
    assert proof.blocking_edges


@pytest.mark.parametrize("first", ["reject", "submit"])
async def test_reject_and_submit_at_the_cap_serialize(pg_race, pg_client, monkeypatch, first):
    """A slot freed first admits the waiting submission; a submission that locked first at
    the cap is refused (409) and the reject still lands. Observed blocking either way."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.api import intake as intake_api

    token, family_s, member = await _ctx(pg_client, f"d3-rej-{uuid.uuid4().hex}@example.com")
    family = uuid.UUID(family_s)
    link = await _mint_link(pg_client, token, family_s, member, password_protect=False)
    seed = async_sessionmaker(pg_race.engine, expire_on_commit=False)
    oldest = (await seed_submissions(family, member, 100, session_factory=seed))[0]
    handle = await _handle(pg_client, link)
    request_session: ContextVar[AsyncSession] = ContextVar("d3_rej_session")
    label_of: ContextVar[str] = ContextVar("d3_rej_label")
    pids: dict[str, int] = {}
    holding, release = asyncio.Event(), asyncio.Event()
    real_audit = intake_api.record_audit
    real_cap = intake_service.assert_pending_intake_capacity

    async def hold_if(label: str):
        if label_of.get() == first == label:
            holding.set()
            await release.wait()

    async def held_audit(*args, **kwargs):
        await hold_if("reject")
        return await real_audit(*args, **kwargs)

    async def held_cap(*args, **kwargs):
        await hold_if("submit")
        return await real_cap(*args, **kwargs)

    async def participant_session():
        session = request_session.get()
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise

    async def act(label: str):
        if label != first:
            await holding.wait()
        async with pg_race.participant(label) as participant:
            pids[label] = participant.pid
            ctx, lab = request_session.set(participant.session), label_of.set(label)
            try:
                if label == "reject":
                    return await pg_client.post(
                        f"/families/{family_s}/intake-submissions/{oldest}/reject",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                return await pg_client.post(_SUBMIT, json=_rich_answers(), headers=handle)
            finally:
                label_of.reset(lab)
                request_session.reset(ctx)

    second = "submit" if first == "reject" else "reject"

    async def witness():
        await holding.wait()
        while second not in pids:
            await asyncio.sleep(0)
        await pg_race.assert_blocked(pids[second], pids[first])
        release.set()

    monkeypatch.setattr(intake_api, "record_audit", held_audit)
    monkeypatch.setattr(intake_service, "assert_pending_intake_capacity", held_cap)
    original = app.dependency_overrides[get_session]
    app.dependency_overrides[get_session] = participant_session
    try:
        a, b, _ = await pg_race.run(lambda: act(first), lambda: act(second), witness)
    finally:
        app.dependency_overrides[get_session] = original
    by_label = {first: a.status_code, second: b.status_code}
    assert by_label["reject"] == 200
    assert by_label["submit"] == (200 if first == "reject" else 409)
    async with pg_race.observer() as session:
        pending = await session.scalar(
            select(func.count())
            .select_from(IntakeSubmission)
            .where(IntakeSubmission.family_id == family, IntakeSubmission.status == "pending")
        )
        used = (await session.get(IntakeLink, uuid.UUID(link["id"]))).use_count
    assert pending == (100 if first == "reject" else 99)
    assert used == (1 if first == "reject" else 0)


@pytest.mark.foundation_redis
async def test_intake_detail_admission(pg_client, monkeypatch):
    """The reviewed limiter's evidence: the real closed script on real Redis, through the
    real detail route, refusing before the row or its answers are read."""
    import os

    from redis.asyncio import Redis

    import app.api.intake as intake_api
    from app.deps import get_redis

    token, family, member = await _ctx(pg_client, f"d3-detail-{uuid.uuid4().hex}@example.com")
    (sub_id,) = await seed_submissions(family, member, 1)
    path = f"/families/{family}/intake-submissions/{sub_id}"
    headers = {"Authorization": f"Bearer {token}"}
    key = f"rl:intake-detail:family:{family}"
    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        app.dependency_overrides[get_redis] = lambda: redis
        try:
            first = await pg_client.get(path, headers=headers)
            assert first.status_code == 200, first.text
            assert await redis.hget(key, "count") == b"1"
            assert 0 < await redis.pttl(key) <= 60_000
            await redis.hset(key, "count", 120)

            async def forbidden(*_args, **_kwargs):
                pytest.fail("answers were read after admission refused")

            monkeypatch.setattr(intake_api, "_answers_or_refuse", forbidden)
            refused = await pg_client.get(path, headers=headers)
            assert refused.status_code == 429, refused.text
            assert refused.headers["Retry-After"] == "60"
        finally:
            await redis.delete(key)
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous


async def test_a_foreign_login_is_refused_while_the_family_lock_is_held(pg_race, pg_client):
    """An outsider is refused by the pre-lock membership check, so it answers
    404 at once even while another backend holds the family's crypto lock."""
    from app.security.locks import acquire_family_crypto_lock
    from tests.intake_admission_cases import auth

    _token_b, family_b, member_b = await _ctx(pg_client, f"d5-lock-b-{uuid.uuid4().hex}@ex.com")
    token_a, _family_a, _ = await _ctx(pg_client, f"d5-lock-a-{uuid.uuid4().hex}@ex.com")
    (theirs,) = await seed_submissions(family_b, member_b, 1)
    async with pg_race.participant("lock-holder") as holder:
        await acquire_family_crypto_lock(holder.session, uuid.UUID(family_b), blocking=True)
        base = f"/families/{family_b}/intake-submissions"
        for method, url in (
            ("GET", base),
            ("GET", f"{base}/{theirs}"),
            ("POST", f"{base}/{theirs}/apply"),
            ("POST", f"{base}/{theirs}/reject"),
        ):
            async with asyncio.timeout(5):  # a lock wait would hang until the holder ends
                response = await pg_client.request(method, url, headers=auth(token_a))
            assert response.status_code == 404, (method, url, response.text)
        await holder.session.rollback()
