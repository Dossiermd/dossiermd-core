"""Actual HTTP writers, independent PG connections, and an observed advisory-lock edge."""

from __future__ import annotations

import asyncio
import datetime
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import pytest
from sqlalchemy import func, select, text

from app.models.idempotency import IdempotencyKey
from app.models.schedule import CalendarEvent
from app.models.supplement import Supplement, SupplementSpan
from tests.regimen_creation_cases import CreationCase
from tests.test_supplements import _context

ACTOR = ContextVar("creation_race_actor", default=None)
SCHEDULE = {
    "pattern": "daily",
    "slots": [{"time": "08:00"}],
    "tz": "Europe/London",
    "anchor_date": "2026-09-07",
    "remind": True,
}


@dataclass
class RaceRun:
    case: CreationCase
    harness: object
    holder_task: asyncio.Task
    waiter_request: tuple
    release_holder: asyncio.Event
    waiter_at_lock: asyncio.Event
    pids: dict
    waiter_key: str
    loser_id: str | None
    before_loser: tuple
    before_counts: tuple
    holder_method: str
    holder_response: object = None
    waiter_response: object = None

    @property
    def holder_pid(self):
        return self.pids["holder"]

    @property
    def waiter_pid(self):
        return self.pids["waiter"]

    async def run(self):
        async def holder():
            return await self.holder_task

        async def waiter():
            token = ACTOR.set("waiter")
            try:
                method, url, body = self.waiter_request
                return await self.case.client.request(
                    method, url, json=body, headers=self.case.auth(self.waiter_key)
                )
            finally:
                ACTOR.reset(token)

        async def coordinate():
            await self.waiter_at_lock.wait()
            assert self.holder_pid != self.waiter_pid
            await self.harness.assert_blocked(self.waiter_pid, self.holder_pid)
            self.release_holder.set()

        try:
            self.holder_response, self.waiter_response, _ = await self.harness.run(
                holder, waiter, coordinate
            )
        finally:
            self.release_holder.set()

    async def active_count(self):
        from app.services.supplement import _live_on

        async with self.harness.observer() as session:
            rows = (
                await session.scalars(
                    select(Supplement).where(Supplement.family_id == uuid.UUID(self.case.family_id))
                )
            ).all()
            return sum(
                bool(
                    _live_on(
                        s,
                        datetime.datetime(2026, 9, 7, 12, tzinfo=datetime.UTC),
                        datetime.date(2026, 9, 7),
                    )
                )
                for s in rows
            )

    async def created_counts(self):
        async with self.harness.observer() as session:
            counts = [
                await session.scalar(
                    select(func.count())
                    .select_from(model)
                    .where(model.family_id == uuid.UUID(self.case.family_id))
                )
                for model in (Supplement, SupplementSpan, CalendarEvent)
            ]
            receipts = await session.scalar(
                select(func.count())
                .select_from(IdempotencyKey)
                .where(
                    IdempotencyKey.endpoint == f"supplement:{uuid.UUID(self.case.family_id).hex}"
                )
            )
            return (*counts, receipts)

    async def loser_state(self):
        if self.loser_id is None:
            return ()
        async with self.harness.observer() as session:
            ident = uuid.UUID(self.loser_id)
            row = await session.get(Supplement, ident)
            spans = list(
                (
                    await session.execute(
                        select(
                            SupplementSpan.id, SupplementSpan.started_on, SupplementSpan.ended_on
                        )
                        .where(SupplementSpan.supplement_id == ident)
                        .order_by(SupplementSpan.id)
                    )
                ).all()
            )
            events = list(
                (
                    await session.execute(
                        select(CalendarEvent.id, CalendarEvent.scheduled_for)
                        .where(CalendarEvent.supplement_id == ident)
                        .order_by(CalendarEvent.id)
                    )
                ).all()
            )
            return (row.active, row.ended_on, row.payload_ciphertext, row.updated_at, spans, events)

    async def waiter_side_effect_count(self):
        assert await self.loser_state() == self.before_loser
        async with self.harness.observer() as session:
            receipts = await session.scalar(
                select(func.count())
                .select_from(IdempotencyKey)
                .where(
                    IdempotencyKey.key == self.waiter_key,
                    IdempotencyKey.endpoint == f"supplement:{uuid.UUID(self.case.family_id).hex}",
                )
            )
        after = await self.created_counts()
        # The winner alone opens one period, arms one event, and (for POST) one receipt.
        delta = tuple(a - b for a, b in zip(after, self.before_counts, strict=True))
        assert delta == ((1, 1, 1, 1) if self.holder_method == "POST" else (0, 1, 1, 0))
        return receipts


@asynccontextmanager
async def staged_creation_race(client, pg_race, monkeypatch, scenario, first="a"):
    import app.api.supplement as route

    token, fid, mid = await _context(client, f"creation-race-{uuid.uuid4().hex}@example.com")
    case = CreationCase(client, token, fid, mid)
    monkeypatch.setattr(
        route, "_now", lambda: datetime.datetime(2026, 9, 7, 12, tzinfo=datetime.UTC)
    )
    monkeypatch.setattr(route, "_today", lambda: datetime.date(2026, 9, 7))
    body = case.body(schedule=SCHEDULE)
    targets = []
    count = 2 if scenario == "restart_restart" else 1 if scenario == "create_restart" else 0
    for n in range(count):
        target = await case.create(name=f"Stopped {n}", schedule=SCHEDULE)
        response = await client.patch(
            f"{case.url}/{target['id']}",
            json={"active": False, "name": "Ramipril"},
            headers=case.auth(),
        )
        assert response.status_code == 200
        targets.append(target["id"])
    ops = {"a": ("POST", case.url, body), "b": ("POST", case.url, body)}
    if scenario == "create_restart":
        ops["b"] = ("PATCH", f"{case.url}/{targets[0]}", {"active": True})
    elif scenario == "restart_restart":
        ops = {
            label: ("PATCH", f"{case.url}/{ident}", {"active": True})
            for label, ident in zip(("a", "b"), targets, strict=True)
        }
    elif scenario == "review_edit":
        candidate = await case.create(schedule=SCHEDULE)
        review = await client.post(case.url, json=body, headers=case.auth("review-race-original"))
        assert review.status_code == 409
        ops = {
            "a": ("PATCH", f"{case.url}/{candidate['id']}", {"active": False}),
            "b": (
                "POST",
                case.url,
                {
                    **body,
                    "confirm_duplicate": True,
                    "review_version": review.json()["detail"]["review_version"],
                },
            ),
        }
    other = "b" if first == "a" else "a"
    holder_method, holder_url, holder_body = ops[first]
    waiter_key = (
        "creation-race-same-key" if scenario == "same_key" else f"creation-race-waiter-{other}"
    )
    holder_key = waiter_key if scenario == "same_key" else f"creation-race-holder-{first}"
    held, release, at_lock = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pids = {}
    real_lock = route.acquire_family_crypto_lock

    async def lock(session, family_id, **kwargs):
        if str(family_id) == fid and ACTOR.get() == "waiter":
            pids["waiter"] = await session.scalar(text("SELECT pg_backend_pid()"))
            at_lock.set()
        return await real_lock(session, family_id, **kwargs)

    monkeypatch.setattr(route, "acquire_family_crypto_lock", lock)

    def staged(real):
        async def call(session, **kwargs):
            result = await real(session, **kwargs)
            if str(result.family_id) == fid and ACTOR.get() == "holder":
                pids["holder"] = await session.scalar(text("SELECT pg_backend_pid()"))
                held.set()
                await release.wait()
            return result

        return call

    monkeypatch.setattr(route, "create_supplement", staged(route.create_supplement))
    monkeypatch.setattr(route, "update_supplement", staged(route.update_supplement))

    async def start():
        label = ACTOR.set("holder")
        try:
            return await client.request(
                holder_method, holder_url, json=holder_body, headers=case.auth(holder_key)
            )
        finally:
            ACTOR.reset(label)

    # Snapshot and account/crypto setup are outside the five-second interleaving watchdog.
    loser = ops[other][1].rsplit("/", 1)[-1] if ops[other][0] == "PATCH" else None
    task = None
    race = RaceRun(
        case,
        pg_race,
        None,
        ops[other],
        release,
        at_lock,
        pids,
        waiter_key,
        loser,
        (),
        (),
        holder_method,
    )
    race.before_loser = await race.loser_state()
    race.before_counts = await race.created_counts()
    try:
        task = asyncio.create_task(start())
        race.holder_task = task
        await asyncio.wait_for(held.wait(), timeout=60)
        yield race
    finally:
        release.set()
        if task is not None:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["a", "b"])
@pytest.mark.parametrize("scenario", ["create_create", "create_restart", "restart_restart"])
async def test_concurrent_regimen_activation_requires_review(
    pg_client, pg_race, monkeypatch, scenario, first
):
    async with staged_creation_race(pg_client, pg_race, monkeypatch, scenario, first) as race:
        await race.run()
        assert sorted([race.holder_response.status_code, race.waiter_response.status_code]) in (
            [201, 409],
            [200, 409],
        )
        assert race.waiter_response.json()["detail"]["code"] == "regimen_duplicate_review_required"
        assert await race.active_count() == 1
        assert await race.waiter_side_effect_count() == 0


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["a", "b"])
async def test_concurrent_same_key_create_returns_one_resource(
    pg_client, pg_race, monkeypatch, first
):
    async with staged_creation_race(pg_client, pg_race, monkeypatch, "same_key", first) as race:
        await race.run()
        assert race.holder_response.status_code == race.waiter_response.status_code == 201
        assert race.holder_response.json()["id"] == race.waiter_response.json()["id"]
        assert await race.created_counts() == (1, 1, 1, 1)


@pytest.mark.pg
@pytest.mark.pg_race
async def test_review_confirm_races_candidate_edit(pg_client, pg_race, monkeypatch):
    async with staged_creation_race(pg_client, pg_race, monkeypatch, "review_edit") as race:
        await race.run()
        assert race.holder_response.status_code == 200
        assert race.waiter_response.status_code == 409
        assert race.waiter_response.json()["detail"]["code"] == "regimen_duplicate_review_changed"
        assert race.waiter_response.json()["detail"]["candidates"] == []
        assert await race.active_count() == 0
        after = await race.created_counts()
        assert after == (
            race.before_counts[0],
            race.before_counts[1],
            race.before_counts[2] - 1,
            race.before_counts[3],
        )
